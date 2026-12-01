from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator
from zoneinfo import ZoneInfo

from stocknews_scoring.daily_prices import MARKET_ZONES

from .config import CustomFeed
from .markets import regular_trade
from .timeutil import isoformat, parse_datetime, utc_now


def _trade_time_key(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    try:
        return parse_datetime(value).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return ""


def _display_payload(previous: str, incoming: str) -> str:
    old, new = json.loads(previous), json.loads(incoming)
    volume = old.get("volume")
    if old.get("stale") or not isinstance(volume, (int, float)) or volume <= 0:
        return incoming
    if new.get("volume") == 0:
        return previous
    if (new.get("volume") == volume and new.get("last") == old.get("last")
            and _trade_time_key(old.get("as_of"))[:10] == _trade_time_key(new.get("as_of"))[:10]):
        return previous
    return incoming


QUOTES_TABLE = """CREATE TABLE IF NOT EXISTS quotes_cache (
    instrument_id TEXT NOT NULL,
    source TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    refresh_failed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (instrument_id, source)
)"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
    id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name_zh TEXT,
    name_en TEXT,
    currency TEXT NOT NULL,
    instrument_type TEXT,
    tradable_for_mainland INTEGER NOT NULL DEFAULT 1,
    hk_stock_connect INTEGER,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_instruments_market ON instruments(market);
CREATE INDEX IF NOT EXISTS idx_instruments_symbol ON instruments(symbol);
CREATE TABLE IF NOT EXISTS watchlist (
    instrument_id TEXT PRIMARY KEY REFERENCES instruments(id),
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    title_original TEXT,
    title_norm TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_url TEXT,
    author TEXT,
    published_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'zh',
    instrument_hints_json TEXT NOT NULL DEFAULT '[]',
    related_sources_json TEXT NOT NULL DEFAULT '[]',
    dup_count INTEGER NOT NULL DEFAULT 0,
    scored_at TEXT,
    title_zh TEXT,
    signal TEXT,
    reason TEXT,
    analysis TEXT,
    instruments_json TEXT NOT NULL DEFAULT '[]',
    is_rumor INTEGER,
    verification_status TEXT,
    credibility INTEGER,
    sentiment REAL,
    impact_score REAL,
    model_version TEXT,
    event_type TEXT,
    score_breakdown_json TEXT,
    reaction_at TEXT,
    translation_attempted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_scored ON news(scored_at, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_title_norm ON news(title_norm);
CREATE TABLE IF NOT EXISTS news_score_history (
    news_id TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    model_version TEXT NOT NULL,
    published_at TEXT NOT NULL,
    title TEXT NOT NULL,
    title_original TEXT,
    summary TEXT NOT NULL,
    source_name TEXT NOT NULL,
    signal TEXT NOT NULL,
    instruments_json TEXT NOT NULL,
    impact_score REAL NOT NULL,
    is_rumor INTEGER,
    credibility INTEGER,
    score_breakdown_json TEXT,
    reaction_at TEXT,
    event_type TEXT,
    PRIMARY KEY (news_id, scored_at)
);
CREATE INDEX IF NOT EXISTS idx_score_history_published ON news_score_history(published_at);
CREATE INDEX IF NOT EXISTS idx_score_history_time ON news_score_history(scored_at);
CREATE TABLE IF NOT EXISTS news_event_aliases (
    news_id TEXT PRIMARY KEY,
    event_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_event_aliases_event ON news_event_aliases(event_id);
CREATE TABLE IF NOT EXISTS news_impact_changes (
    seq INTEGER PRIMARY KEY,
    news_id TEXT NOT NULL REFERENCES news(id) ON DELETE CASCADE,
    changed_at TEXT NOT NULL,
    before_score REAL,
    after_score REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_impact_changes_time ON news_impact_changes(changed_at);
CREATE INDEX IF NOT EXISTS idx_impact_changes_news ON news_impact_changes(news_id,seq DESC);
CREATE TABLE IF NOT EXISTS source_health (
    name TEXT PRIMARY KEY,
    last_success_at TEXT,
    error_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS history_cache (
    cache_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_rank_snapshots (
    version TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    ids TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""

_SCORE_HISTORY_COLUMNS = (
    "news_id,scored_at,model_version,published_at,title,title_original,summary,source_name,"
    "signal,instruments_json,impact_score,is_rumor,credibility,score_breakdown_json,reaction_at,event_type"
)
_SCORE_HISTORY_VALUES = (
    "{row}id,{row}scored_at,COALESCE({row}model_version,'legacy-unknown'),{row}published_at,"
    "COALESCE({row}title_zh,{row}title),{row}title_original,{row}summary,{row}source_name,"
    "{row}signal,{row}instruments_json,{row}impact_score,{row}is_rumor,{row}credibility,"
    "{row}score_breakdown_json,{row}reaction_at,{row}event_type"
)


def decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


class Database:
    def __init__(self, path: str | Path, *, custom_feeds: tuple[CustomFeed, ...] = ()):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init(custom_feeds)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.text_factory = decode_text
        conn.row_factory = sqlite3.Row
        conn.create_function("rank_publish_at_commit", 0, lambda: 1)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
            if conn.in_transaction and conn.total_changes:
                marked = conn.execute("UPDATE meta SET value=? WHERE key='rank_inputs_dirty'", (isoformat(utc_now()),))
                if marked.rowcount:
                    conn.execute("DELETE FROM meta WHERE key='rank_inputs_dirty'")
            conn.commit()
        finally:
            conn.close()

    def init(self, custom_feeds: tuple[CustomFeed, ...] = ()) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(QUOTES_TABLE)
            if "source" not in {row["name"] for row in conn.execute("PRAGMA table_info(quotes_cache)")}:
                conn.execute("ALTER TABLE quotes_cache RENAME TO quotes_cache_legacy")
                conn.execute(QUOTES_TABLE)
                conn.execute("""INSERT INTO quotes_cache(instrument_id, source, payload_json, fetched_at)
                    SELECT instrument_id, 'unknown', payload_json, fetched_at FROM quotes_cache_legacy""")
                conn.execute("DROP TABLE quotes_cache_legacy")
            self._init_trade_volumes(conn)
            if "instrument_type" not in {row["name"] for row in conn.execute("PRAGMA table_info(instruments)")}:
                conn.execute("ALTER TABLE instruments ADD COLUMN instrument_type TEXT")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(news)")}
            migrations = {
                "title_original": "TEXT",
                "summary_original": "TEXT",
                "cluster_scoring_summary": "TEXT",
                "analysis": "TEXT",
                "event_type": "TEXT",
                "score_breakdown_json": "TEXT",
                "reaction_at": "TEXT",
                "reaction_trades_json": "TEXT NOT NULL DEFAULT '{}'",
                "related_sources_json": "TEXT NOT NULL DEFAULT '[]'",
                "translation_attempted_at": "TEXT",
                "llm_pending": "INTEGER NOT NULL DEFAULT 0",
                "llm_attempted_at": "TEXT",
                "rumor_status": "TEXT",
                "rumor_status_at": "TEXT",
                "rumor_claim": "TEXT",
                "rumor_started_at": "TEXT",
                "rumor_alert_at": "TEXT",
                "rumor_assessment_json": "TEXT",
                "filing_issuer_ids_json": "TEXT",
                "feed_pending": "INTEGER",
                "feed_tier": "INTEGER",
                "row_valid": "INTEGER",
            }
            for name, kind in migrations.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE news ADD COLUMN {name} {kind}")
            if "trade_time" not in {row["name"] for row in conn.execute("PRAGMA table_info(news_impact_changes)")}:
                conn.execute("ALTER TABLE news_impact_changes ADD COLUMN trade_time TEXT")
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_impact_trade ON news_impact_changes(news_id,trade_time,seq)
                            WHERE trade_time IS NOT NULL""")
            upgrade_filing_issuers = "filing_issuer_ids_json" not in columns
            if upgrade_filing_issuers:
                # NULL means the filing's own tags are unrecoverable. An empty
                # union also proves that the original had no tags.
                conn.execute("""UPDATE news SET filing_issuer_ids_json=instrument_hints_json
                    WHERE source_type='official' AND ((dup_count=0 AND related_sources_json='[]')
                        OR instrument_hints_json='[]')""")
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_news_unscored_valid ON news(scored_at)
                WHERE scored_at IS NULL AND COALESCE(row_valid,1)=1""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_news_unchecked ON news(id) WHERE row_valid IS NULL")
            # Plain SQLite writers also invalidate the cached check. A change
            # to the cache itself must not recursively dirty the same row.
            conn.execute("""CREATE TRIGGER IF NOT EXISTS news_validate_changes AFTER UPDATE ON news
                WHEN NEW.row_valid IS NOT NULL AND NEW.row_valid IS OLD.row_valid
                BEGIN UPDATE news SET row_valid=NULL WHERE id=NEW.id; END""")
            self._init_score_history(conn)
            conn.execute("""INSERT OR IGNORE INTO source_health(name,last_success_at)
                SELECT substr(key,length('source_success:')+1),value FROM meta
                WHERE key GLOB 'source_success:*' AND value<>''""")
            conn.execute("DELETE FROM meta WHERE key GLOB 'source_success:*'")
            health_columns = {row["name"] for row in conn.execute("PRAGMA table_info(source_health)")}
            for name, kind in {
                "consecutive_failures": "INTEGER NOT NULL DEFAULT 0", "last_error": "TEXT",
                "last_activity_at": "TEXT", "cooldown_until": "TEXT", "probe_until": "TEXT",
                "backoff_minutes": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if name not in health_columns:
                    conn.execute(f"ALTER TABLE source_health ADD COLUMN {name} {kind}")
            # Earlier releases did not record when errors occurred. Give such rows a grace day.
            conn.execute("""UPDATE source_health SET last_activity_at=CASE
                WHEN error_count=0 AND last_success_at IS NOT NULL THEN last_success_at ELSE ? END
                WHERE last_activity_at IS NULL""", (isoformat(utc_now()),))
            migration = "news_custom_provenance_v1"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .legacy_custom_feeds import migrate_custom_provenance
                migrate_custom_provenance(conn, custom_feeds)
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            migration = "news_structured_corroboration_v1"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .news_store import invalidate_summary_corroboration
                invalidate_summary_corroboration(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            migration = "news_community_privacy_r5"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                conn.execute("""UPDATE news SET source_type='social',author=NULL,summary='',scored_at=NULL
                    WHERE source_type='social' OR (source_type NOT IN ('custom_rss','legacy_rss') AND source_name LIKE 'Reddit r/%')""")
                conn.execute("""UPDATE news_score_history SET summary=''
                    WHERE source_name LIKE 'Reddit r/%' OR news_id IN (SELECT id FROM news WHERE source_type='social')""")
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            migration = "news_cluster_migration_r3"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .event_cluster import migrate_duplicate_rows
                removed = migrate_duplicate_rows(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(removed)))
            migration = "news_business_cluster_r6"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .event_cluster import migrate_duplicate_rows
                removed = migrate_duplicate_rows(conn, business_only=True)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(removed)))
            migration = "news_flash_reprints_r7"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .event_cluster import migrate_flash_reprints
                removed = migrate_flash_reprints(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(removed)))
            migration = "news_event_aliases_r8"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                self._backfill_event_aliases(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            self._init_impact_changes(conn)
            migration = "news_flash_titles_r9"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .flash_titles import migrate_flash_titles
                changed = migrate_flash_titles(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            migration = "news_impact_caps_r9"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .news_store import migrate_impact_caps
                changed = migrate_impact_caps(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            migration = "news_rumor_status_r10"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .event_cluster import backfill_rumor_status
                backfill_rumor_status(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rumor_alert ON news(rumor_alert_at) WHERE rumor_alert_at IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rumor_started ON news(rumor_started_at) WHERE rumor_started_at IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_news_claim ON news(rumor_claim) WHERE rumor_claim IS NOT NULL")
            migration = "news_llm_claims_r16v2"
            legacy_claims = not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone()
            if legacy_claims:
                from .rumors import reset_legacy_claims
                reset_legacy_claims(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
            migration = "news_claim_evidence_r16v2"
            if legacy_claims or upgrade_filing_issuers or not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .rumors import recheck_stored_claims
                recheck_stored_claims(conn)
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (migration,))
            from .news_store import init_feed_ranking
            init_feed_ranking(conn)
            migration = "news_summaries_r11"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .flash_titles import migrate_summaries
                changed = migrate_summaries(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            migration = "news_summaries_r15"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .flash_titles import restore_summaries
                changed = restore_summaries(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            if "cluster_scoring_summary" not in columns:
                from .flash_titles import cluster_body
                from .migration_rows import valid_news_rows
                candidates = conn.execute("""SELECT * FROM news WHERE dup_count>0 AND summary_original IS NOT NULL
                                          AND cluster_scoring_summary IS NULL AND source_type<>'social'""")
                for row in valid_news_rows(candidates):
                    body = cluster_body(row["summary_original"], row["summary"])
                    if body != row["summary_original"]:
                        conn.execute("UPDATE news SET cluster_scoring_summary=? WHERE id=?", (body, row["id"]))
            migration = "news_qa_caps_r11"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .news_store import _refresh_feed_flags, migrate_impact_caps
                changed = migrate_impact_caps(conn, qa_only=True)
                _refresh_feed_flags(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            migration = "news_qa_caps_r15"
            if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
                from .news_store import repair_forecast_caps
                changed = repair_forecast_caps(conn)
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (migration, str(changed)))
            from .migration_rows import refresh_news_validity
            refresh_news_validity(conn)

    @contextmanager
    def news_snapshot(self) -> Iterator[sqlite3.Connection]:
        """Check changed rows before filtering, ranking or paginating this snapshot."""
        from .migration_rows import refresh_news_validity
        with self.connect() as conn:
            query_only = False
            try:
                query_only = bool(conn.execute("PRAGMA query_only").fetchone()[0])
            except sqlite3.Error:
                pass
            if not query_only:
                try:
                    conn.execute("BEGIN")
                    if conn.execute("SELECT 1 FROM news WHERE row_valid IS NULL LIMIT 1").fetchone():
                        conn.rollback()
                        conn.execute("BEGIN IMMEDIATE")
                        refresh_news_validity(conn)
                except sqlite3.OperationalError:
                    try:
                        conn.execute("BEGIN")
                    except sqlite3.OperationalError:
                        pass
            yield conn

    @staticmethod
    def _init_impact_changes(conn: sqlite3.Connection) -> None:
        migration = "news_impact_changes_r8"
        if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
            # Old scoring snapshots record rescoring; only the latest pre-upgrade reaction is available.
            conn.execute("""WITH points AS (
                SELECT n.id, max(rtrim(h.scored_at,'Z'),coalesce(rtrim(h.reaction_at,'Z'),'')) AS stamp,
                       h.impact_score AS score,0 AS live,h.news_id AS member
                FROM news_score_history h LEFT JOIN news_event_aliases a ON h.news_id=a.news_id
                JOIN news n ON n.id=coalesce(a.event_id,h.news_id)
                UNION ALL SELECT id,max(rtrim(scored_at,'Z'),coalesce(rtrim(reaction_at,'Z'),'')),
                       impact_score,1,id FROM news WHERE scored_at IS NOT NULL AND impact_score IS NOT NULL
            ), changes AS (
                SELECT *,lag(score) OVER (PARTITION BY id ORDER BY stamp,live,member) AS prev FROM points
            ) INSERT INTO news_impact_changes(news_id,changed_at,before_score,after_score)
              SELECT id,stamp,prev,score FROM changes WHERE prev IS NOT score ORDER BY id,stamp,live,member""")
            conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))
        previous = "(SELECT after_score FROM news_impact_changes WHERE news_id=NEW.id ORDER BY seq DESC LIMIT 1)"
        for suffix, event in (("insert", "INSERT"), ("update", "UPDATE OF scored_at,impact_score")):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS news_impact_{suffix} AFTER {event} ON news
                WHEN NEW.scored_at IS NOT NULL AND NEW.impact_score IS NOT NULL AND {previous} IS NOT NEW.impact_score
                BEGIN
                    INSERT INTO news_impact_changes(news_id,changed_at,before_score,after_score)
                    VALUES(NEW.id,max(rtrim(NEW.created_at,'Z'),rtrim(NEW.scored_at,'Z'),
                        coalesce(rtrim(NEW.reaction_at,'Z'),'')),{previous},NEW.impact_score);
                END""")

    @staticmethod
    def _backfill_event_aliases(conn: sqlite3.Connection) -> None:
        from .collectors import make_news_id
        from .event_cluster import public_related_sources
        from .migration_rows import valid_news_rows

        # Old archives have no cluster ID. Only link removed articles with a provable identity.
        conn.execute("""INSERT OR IGNORE INTO news_event_aliases(news_id,event_id)
            SELECT DISTINCT h.news_id,NULL FROM news_score_history h
            WHERE NOT EXISTS (SELECT 1 FROM news n WHERE n.id=h.news_id)""")
        for row in valid_news_rows(conn.execute("SELECT * FROM news WHERE related_sources_json<>'[]'")):
            for source in public_related_sources(row):
                if source.get("source_name") and source.get("source_url"):
                    old_id = make_news_id(source["source_name"], source["source_url"], "")
                    conn.execute("UPDATE news_event_aliases SET event_id=? WHERE news_id=? AND event_id IS NULL",
                                 (row["id"], old_id))

    @staticmethod
    def _init_score_history(conn: sqlite3.Connection) -> None:
        if "event_type" not in {row["name"] for row in conn.execute("PRAGMA table_info(news_score_history)")}:
            conn.execute("ALTER TABLE news_score_history ADD COLUMN event_type TEXT")
            conn.execute("""UPDATE news_score_history AS h SET event_type=n.event_type FROM news AS n
                            WHERE n.id=h.news_id AND n.scored_at=h.scored_at""")
            for suffix in ("insert", "update"):
                conn.execute(f"DROP TRIGGER IF EXISTS news_score_history_{suffix}")
        trigger_values = _SCORE_HISTORY_VALUES.format(row="NEW.")
        for suffix, event, changed in (
            ("insert", "INSERT", ""),
            ("update", "UPDATE OF scored_at", "AND NEW.scored_at IS NOT OLD.scored_at"),
        ):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS news_score_history_{suffix}
                AFTER {event} ON news
                WHEN NEW.scored_at IS NOT NULL AND NEW.signal IS NOT NULL AND NEW.impact_score IS NOT NULL {changed}
                BEGIN
                    INSERT OR IGNORE INTO news_score_history({_SCORE_HISTORY_COLUMNS}) VALUES({trigger_values});
                END""")
        migration = "news_score_history_r3"
        if not conn.execute("SELECT 1 FROM meta WHERE key=?", (migration,)).fetchone():
            existing_values = _SCORE_HISTORY_VALUES.format(row="")
            conn.execute(f"""INSERT OR IGNORE INTO news_score_history({_SCORE_HISTORY_COLUMNS})
                SELECT {existing_values} FROM news
                WHERE scored_at IS NOT NULL AND signal IS NOT NULL AND impact_score IS NOT NULL""")
            conn.execute("INSERT INTO meta(key,value) VALUES(?, '1')", (migration,))

    def begin_source_attempt(self, name: str) -> bool:
        """Skip an open circuit. Only one caller may probe an expired circuit, even across workers."""
        with self.connect() as conn:
            row = conn.execute("SELECT cooldown_until FROM source_health WHERE name=?", (name,)).fetchone()
            if not row or not row[0]:
                return True
            now = utc_now()
            if parse_datetime(row[0]) > now:
                return False
            # A lost worker cannot leave a permanent half-open reservation.
            return bool(conn.execute("""UPDATE source_health SET probe_until=? WHERE name=?
                AND julianday(cooldown_until)<=julianday(?) AND
                (probe_until IS NULL OR julianday(probe_until)<=julianday(?))""",
                (isoformat(now + timedelta(minutes=2)), name, isoformat(now), isoformat(now))).rowcount)

    def release_source_probe(self, name: str) -> None:
        """A transport limiter skipped the call after admission."""
        with self.connect() as conn:
            conn.execute("UPDATE source_health SET probe_until=NULL WHERE name=? AND probe_until IS NOT NULL", (name,))

    def record_source_success(self, name: str, *, partial: bool = False) -> None:
        with self.connect() as conn:
            now = isoformat(utc_now())
            conn.execute(
                """INSERT INTO source_health(name,last_success_at,last_activity_at,error_count) VALUES(?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET last_success_at=MAX(
                    COALESCE(source_health.last_success_at,''), excluded.last_success_at),
                    last_activity_at=excluded.last_activity_at, consecutive_failures=0, last_error=NULL,
                    cooldown_until=NULL, probe_until=NULL, backoff_minutes=0,
                    error_count=source_health.error_count+excluded.error_count""", (name, now, now, int(partial)),
            )

    def record_source_error(self, name: str, error: Exception | None = None, *, retry_after: float = 0) -> None:
        # Exception text / URLs / response bodies may include private credentials.
        status_code = getattr(getattr(error, "response", None), "status_code", None)
        reason = type(error).__name__[:64] if error is not None else "No usable data"
        if isinstance(status_code, int):
            reason = f"HTTP {status_code}"
        with self.connect() as conn:
            now = utc_now()
            row = conn.execute("""INSERT INTO source_health
                (name,error_count,consecutive_failures,last_error,last_activity_at) VALUES(?,1,1,?,?)
                ON CONFLICT(name) DO UPDATE SET error_count=error_count+1,
                consecutive_failures=consecutive_failures+1, last_error=excluded.last_error,
                last_activity_at=excluded.last_activity_at
                RETURNING consecutive_failures,cooldown_until,backoff_minutes""",
                (name, reason, isoformat(now))).fetchone()
            # In-flight failures still count, but cannot repeatedly extend an already open window.
            if row[0] >= 5 and (not row[1] or parse_datetime(row[1]) <= now):
                minutes = min(60, max(5, 2 * row[2]))
                conn.execute("""UPDATE source_health SET cooldown_until=?,backoff_minutes=?,probe_until=NULL
                    WHERE name=?""", (isoformat(now + timedelta(minutes=minutes)), minutes, name))
            elif row[1] and parse_datetime(row[1]) <= now:
                conn.execute("UPDATE source_health SET cooldown_until=NULL,probe_until=NULL WHERE name=?", (name,))
            if retry_after > 0:
                until = isoformat(now + timedelta(seconds=retry_after))
                conn.execute("""UPDATE source_health SET cooldown_until=?,probe_until=NULL WHERE name=?
                    AND (cooldown_until IS NULL OR julianday(cooldown_until)<julianday(?))""", (until, name, until))

    def source_health(self, configured: set[str] | None = None) -> dict[str, dict[str, str | int | None]]:
        now = utc_now()
        with self.connect() as conn:
            if configured is not None:
                conn.execute("""DELETE FROM source_health WHERE julianday(last_activity_at)<julianday(?)
                    AND name NOT IN (SELECT value FROM json_each(?))""",
                    (isoformat(now - timedelta(days=1)), json.dumps(sorted(configured))))
            result = {}
            for row in conn.execute("""SELECT name,last_success_at,error_count,consecutive_failures,last_error,
                                      cooldown_until FROM source_health ORDER BY name"""):
                item = dict(row)
                if item["cooldown_until"] and parse_datetime(item["cooldown_until"]) > now:
                    status = "cooling"
                else:
                    item["cooldown_until"] = None
                    if not item["last_success_at"] or row["cooldown_until"]:
                        status = "down"
                    else:
                        status = "degraded" if item["consecutive_failures"] else "ok"
                name = item.pop("name")
                item["status"] = status
                result[name] = item
            return result

    def scorer_counts_since(self, cutoff: str, until: str) -> dict[str, int]:
        counts = dict.fromkeys(("openai", "kimi", "codex", "heuristic"), 0)
        with self.connect() as conn:
            for version, count in conn.execute("""SELECT model_version,COUNT(*) FROM news_score_history
                    WHERE scored_at BETWEEN ? AND ? GROUP BY model_version""", (cutoff, until)):
                for provider in counts:
                    if version.startswith(provider):
                        counts[provider] += count
                        break
        return counts

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def count(self, table: str) -> int:
        if table not in {"instruments", "watchlist", "news"}:
            raise ValueError("unsupported table")
        with self.connect() as conn:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def storage_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            counts = conn.execute("""SELECT
                (SELECT COUNT(*) FROM news) AS news_count,
                (SELECT COUNT(*) FROM news WHERE scored_at IS NULL AND COALESCE(row_valid,1)=1) AS unscored_news_count,
                (SELECT COUNT(*) FROM watchlist) AS watchlist_count""").fetchone()

        def file_size(suffix: str) -> int:
            try:
                return self.path.with_name(self.path.name + suffix).stat().st_size
            except FileNotFoundError:
                return 0

        return {"db_size_bytes": file_size(""), "wal_size_bytes": file_size("-wal"),
                "shm_size_bytes": file_size("-shm"), **dict(counts)}

    @staticmethod
    def instrument_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["tradable_for_mainland"] = bool(result["tradable_for_mainland"])
        if result.get("hk_stock_connect") is not None:
            result["hk_stock_connect"] = bool(result["hk_stock_connect"])
        aliases = result.pop("aliases_json", "[]")
        result["aliases"] = json.loads(aliases or "[]")
        return result

    def upsert_instruments(
        self, items: list[dict[str, Any]], *, seed_version: str | None = None,
        stock_connect_as_of: str | None = None,
    ) -> int:
        now = isoformat(utc_now())
        with self.connect() as conn:
            if seed_version or stock_connect_as_of:
                conn.execute("BEGIN IMMEDIATE")
            if seed_version and conn.execute(
                "SELECT 1 FROM meta WHERE key='instruments_seed_version' AND value=?", (seed_version,),
            ).fetchone():
                return 0
            if stock_connect_as_of:
                previous = conn.execute("SELECT value FROM meta WHERE key='stock_connect_as_of'").fetchone()
                if previous and previous["value"] > stock_connect_as_of:
                    items = [item for item in items if item["market"] != "HK"]
                else:
                    eligible_ids = [item["id"] for item in items if item.get("hk_stock_connect") is True]
                    if not eligible_ids:
                        raise ValueError("Stock Connect snapshot is empty")
                    conn.execute(
                        """UPDATE instruments SET hk_stock_connect=0,tradable_for_mainland=0,updated_at=?
                        WHERE market='HK' AND (hk_stock_connect IS NOT 0 OR tradable_for_mainland<>0)
                        AND id NOT IN (SELECT value FROM json_each(?))""",
                        (now, json.dumps(eligible_ids)),
                    )
                    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('stock_connect_as_of',?)", (stock_connect_as_of,))
            conn.executemany(
                """INSERT INTO instruments
                (id,market,exchange,symbol,name_zh,name_en,currency,instrument_type,tradable_for_mainland,hk_stock_connect,aliases_json,updated_at)
                VALUES(:id,:market,:exchange,:symbol,:name_zh,:name_en,:currency,:instrument_type,:tradable_for_mainland,:hk_stock_connect,:aliases_json,:updated_at)
                ON CONFLICT(id) DO UPDATE SET market=excluded.market,exchange=excluded.exchange,symbol=excluded.symbol,
                name_zh=COALESCE(excluded.name_zh,instruments.name_zh),
                name_en=COALESCE(excluded.name_en,instruments.name_en),currency=excluded.currency,
                instrument_type=COALESCE(excluded.instrument_type,instruments.instrument_type),
                tradable_for_mainland=excluded.tradable_for_mainland,hk_stock_connect=excluded.hk_stock_connect,
                aliases_json=excluded.aliases_json,updated_at=excluded.updated_at""",
                [
                    {
                        **item,
                        "name_zh": item.get("name_zh"),
                        "name_en": item.get("name_en"),
                        "instrument_type": item.get("instrument_type"),
                        "tradable_for_mainland": int(item.get("tradable_for_mainland", True)),
                        "hk_stock_connect": item.get("hk_stock_connect"),
                        "aliases_json": json.dumps(item.get("aliases", []), ensure_ascii=False),
                        "updated_at": item.get("updated_at", now),
                    }
                    for item in items
                ],
            )
            if seed_version:
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('instruments_seed_version',?)", (seed_version,))
            return len(items)

    def get_instrument(self, instrument_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM instruments WHERE id=?", (instrument_id.upper(),)).fetchone()
            return self.instrument_dict(row) if row else None

    def get_instruments(self, instrument_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = sorted(set(instrument_ids))
        result = {}
        with self.connect() as conn:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                if not chunk:
                    continue
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(f"SELECT * FROM instruments WHERE id IN ({placeholders})", chunk).fetchall()
                result.update({row["id"]: self.instrument_dict(row) for row in rows})
        return result

    def list_instruments(
        self, q: str | None = None, market: str | None = None, limit: int = 20, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        clauses = ["tradable_for_mainland=1"]
        params: list[Any] = []
        if market:
            clauses.append("market=?")
            params.append(market)
        if q:
            like = f"%{q.strip().lower()}%"
            clauses.append("(lower(id) LIKE ? OR lower(symbol) LIKE ? OR lower(name_zh) LIKE ? OR lower(name_en) LIKE ? OR lower(aliases_json) LIKE ?)")
            params.extend([like] * 5)
        where = " AND ".join(clauses)
        with self.connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM instruments WHERE {where}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM instruments WHERE {where} ORDER BY market,symbol LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            return [self.instrument_dict(row) for row in rows], total

    def all_instruments(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM instruments WHERE tradable_for_mainland=1 ORDER BY id").fetchall()
            return [self.instrument_dict(row) for row in rows]

    def list_watchlist(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT w.instrument_id,w.added_at,i.* FROM watchlist w
                JOIN instruments i ON i.id=w.instrument_id ORDER BY w.added_at"""
            ).fetchall()
            return [
                {
                    "instrument_id": row["instrument_id"],
                    "added_at": row["added_at"],
                    "instrument": self.instrument_dict(row),
                }
                for row in rows
            ]

    def import_watchlist(self, instrument_ids: list[str | None]) -> dict[str, Any]:
        ids = [value.upper() if value is not None else None for value in instrument_ids]
        items, invalid = [], []
        added = skipped = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            catalog = {row["id"]: row for row in conn.execute("""
                SELECT i.*, w.added_at FROM instruments i LEFT JOIN watchlist w ON w.instrument_id=i.id
                WHERE i.id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))}
            accepted = set()
            now = isoformat(utc_now())
            for position, instrument_id in enumerate(ids):
                row = catalog.get(instrument_id)
                if instrument_id is None:
                    reason = "invalid_id"
                elif row is None:
                    reason = "not_stock_connect" if instrument_id.endswith(".HK") else "not_found"
                elif row["market"] == "HK" and not row["hk_stock_connect"]:
                    reason = "not_stock_connect"
                elif not row["tradable_for_mainland"]:
                    reason = "not_tradable"
                else:
                    reason = None
                if reason:
                    invalid.append({"position": position, "instrument_id": instrument_id, "error": reason})
                    continue
                if instrument_id in accepted:
                    skipped += 1
                    continue
                accepted.add(instrument_id)
                instrument = self.instrument_dict(row)
                added_at = instrument.pop("added_at")
                if added_at is None:
                    added_at = now
                    conn.execute("INSERT INTO watchlist(instrument_id,added_at) VALUES(?,?)", (instrument_id, now))
                    added += 1
                else:
                    skipped += 1
                items.append({"instrument_id": instrument_id, "added_at": added_at, "instrument": instrument})
        return {"added": added, "skipped": skipped, "invalid": invalid, "items": items}

    def add_watchlist(self, instrument_id: str) -> bool:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO watchlist(instrument_id,added_at) VALUES(?,?)",
                (instrument_id, isoformat(utc_now())),
            )
            return cursor.rowcount > 0

    def remove_watchlist(self, instrument_id: str) -> bool:
        with self.connect() as conn:
            cursor = conn.execute("DELETE FROM watchlist WHERE instrument_id=?", (instrument_id,))
            return cursor.rowcount > 0

    def cache_quote(self, quote: dict[str, Any]) -> None:
        self.cache_quotes([quote])

    def _init_trade_volumes(self, conn: sqlite3.Connection) -> None:
        legacy = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='quote_trade_volumes'").fetchone()
        if legacy:
            conn.execute("""CREATE TABLE quote_trade_volumes(
                instrument_id TEXT PRIMARY KEY, trade_time TEXT NOT NULL, volume REAL NOT NULL)""")
        elif conn.execute("SELECT 1 FROM meta WHERE key='all_quote_observations_v1'").fetchone():
            return
        # Older refreshers could display off-session volume without recording it.
        cached = []
        for row in conn.execute("""SELECT instrument_id,source,payload_json,fetched_at FROM quotes_cache
                                   WHERE json_valid(payload_json)"""):
            q = json.loads(row["payload_json"])
            if not isinstance(q, dict):
                continue
            stamp = _trade_time_key(q.get("as_of"))
            if not stamp or stamp > _trade_time_key(row["fetched_at"]):
                continue
            if (legacy and row["source"] == "eastmoney" and row["instrument_id"].endswith((".SH", ".SZ", ".BJ"))
                    and isinstance(q.get("volume"), (int, float))):
                q["volume"] *= 100  # Before the volume table, mainland Eastmoney cache entries used lots.
            cached.append({**q, "instrument_id": row["instrument_id"]})
        self._record_trade_volumes(conn, cached)
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('all_quote_observations_v1','1')")

    @staticmethod
    def _record_trade_volumes(conn: sqlite3.Connection, quotes: Iterable[dict],
                              a_days: set[str] | None = None) -> list[dict]:
        """Track daily volume across all receipts, preferring in-session trade times."""
        advances = []
        for q in sorted(quotes, key=lambda q: _trade_time_key(q.get("as_of"))):
            volume = q.get("volume")
            stamp = _trade_time_key(q.get("as_of"))
            if q.get("stale") or not stamp or not isinstance(volume, (int, float)) or volume <= 0:
                continue
            key = q["instrument_id"]
            previous = conn.execute("SELECT trade_time,volume FROM quote_trade_volumes WHERE instrument_id=?",
                                    (key,)).fetchone()
            observed_stamp, observed_total = stamp, volume
            advances_both = True
            if previous:
                last, total = previous
                venue = key.rsplit(".", 1)[-1]
                market = venue if venue in MARKET_ZONES else "A"
                zone = ZoneInfo(MARKET_ZONES[market])
                traded = parse_datetime(stamp).astimezone(zone)
                last_traded = parse_datetime(last).astimezone(zone)
                day, last_day = traded.date(), last_traded.date()
                if day < last_day:
                    continue
                if day == last_day:
                    # Off-session snapshots can raise the volume floor. Once we see
                    # an in-session time, only a later in-session time can replace it.
                    time_advances = (regular_trade(market, traded, a_days), stamp) > (
                        regular_trade(market, last_traded, a_days), last)
                    observed_stamp = stamp if time_advances else last
                    observed_total = max(total, volume)
                    if observed_stamp == last and observed_total == total:
                        continue
                    advances_both = time_advances and volume > total
            if advances_both:
                advances.append(q)
            conn.execute("""INSERT INTO quote_trade_volumes VALUES(?,?,?) ON CONFLICT(instrument_id)
                DO UPDATE SET trade_time=excluded.trade_time,volume=excluded.volume""", (key, observed_stamp, observed_total))
        return advances

    def cache_quotes(self, quotes: Iterable[dict[str, Any]], *, failed_ids: Iterable[str] = (),
                     record_observations: bool = False, a_days: set[str] | None = None) -> list[dict]:
        """Commit the display cache and, for live feed receipts, their observed volume together."""
        items = list(quotes)
        failed = set(failed_ids)
        if not items and not failed:
            return []
        attempted = failed | {q["instrument_id"] for q in items}
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            advances = self._record_trade_volumes(conn, items, a_days) if record_observations else []
            confirmed = {(q["instrument_id"], q.get("source"), q["as_of"]) for q in advances}
            conn.executemany(
                "UPDATE quotes_cache SET refresh_failed=? WHERE instrument_id=? AND refresh_failed<>?",
                [(key in failed, key, key in failed) for key in attempted],
            )
            # A delayed response or an undated placeholder cannot erase a later
            # dated trade from the same feed. Older rows may carry a UTC offset.
            conn.create_function("trade_time_key", 1, _trade_time_key, deterministic=True)
            conn.create_function("display_payload", 2, _display_payload, deterministic=True)
            conn.executemany("""INSERT INTO quotes_cache(instrument_id,source,payload_json,fetched_at,refresh_failed)
                VALUES(?,?,?,?,?) ON CONFLICT(instrument_id,source) DO UPDATE SET
                payload_json=CASE WHEN ? THEN excluded.payload_json
                    ELSE display_payload(quotes_cache.payload_json,excluded.payload_json) END,
                fetched_at=excluded.fetched_at
                WHERE (coalesce(json_extract(excluded.payload_json,'$.stale'),0)=0,
                       trade_time_key(json_extract(excluded.payload_json,'$.as_of'))) >=
                      (coalesce(json_extract(quotes_cache.payload_json,'$.stale'),0)=0,
                       trade_time_key(json_extract(quotes_cache.payload_json,'$.as_of')))""", [
                (q["instrument_id"], q.get("source", "unknown"), json.dumps(q, ensure_ascii=False),
                 q.get("fetched_at") or isoformat(utc_now()), q["instrument_id"] in failed,
                 (q["instrument_id"], q.get("source"), q.get("as_of")) in confirmed) for q in items
            ])
        return advances

    def quote_candidates(self, instrument_ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = list(instrument_ids)
        if not ids:
            return []
        with self.connect() as conn:
            rows = conn.execute("""SELECT * FROM quotes_cache
                WHERE instrument_id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))
            return [{**json.loads(row["payload_json"]), "source": row["source"], "fetched_at": row["fetched_at"],
                     "refresh_failed": bool(row["refresh_failed"])} for row in rows]

    def cache_history(self, key: str, history: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO history_cache(cache_key,payload_json,fetched_at) VALUES(?,?,?)
                ON CONFLICT(cache_key) DO UPDATE SET payload_json=excluded.payload_json,fetched_at=excluded.fetched_at""",
                (key, json.dumps(history, ensure_ascii=False), isoformat(utc_now())),
            )

    def get_cached_history(self, key: str, max_age_seconds: float) -> dict[str, Any] | None:
        from .timeutil import parse_datetime
        with self.connect() as conn:
            row = conn.execute("SELECT payload_json,fetched_at FROM history_cache WHERE cache_key=?", (key,)).fetchone()
        if not row or (utc_now() - parse_datetime(row["fetched_at"])).total_seconds() > max_age_seconds:
            return None
        return json.loads(row["payload_json"])
