from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
from collections import Counter
from contextlib import contextmanager
from dataclasses import astuple, dataclass, replace
from datetime import datetime, timedelta
from sqlite3 import Connection
from typing import Any, Iterable, Iterator

from stocknews_scoring import InstrumentLite, InstrumentRef, RawNews, ScoreBreakdown, ScoreResult
from stocknews_scoring.claims import normalize_claim
from stocknews_scoring.heuristic import COMMUNITY_DISCUSSION_REASON, EntityMatcher, clean_title, low_information_qa, market_context, rumor_text, source_assessment
from stocknews_scoring.scorer import CURRENT_MODEL_VERSIONS
from stocknews_scoring.models import UNVERIFIED_RSS_TYPES
from stocknews_scoring.prompts import PROMPT_VERSION as _PROMPT_VERSION
from stocknews_scoring.weights import INVESTOR_QA_MAX_SCORE, QUOTE_MAX_SCORE, corroboration_count, impact_score

from .cn_access import mainland_access
from .flash_feeds import FLASH_URLS
from .db import Database, decode_text
from .event_cluster import (
    CLUSTER_WINDOW, EventMatcher, can_cluster_before_scoring, cluster_title, community_discussion_count, community_discussion_source_count,
    corroborating_source_count, flash_reprint, is_community_source, merge_cluster,
    normalize_title, public_related_sources,
)
from .flash_titles import clean_summary, scoring_summary, split_flash_title
from .indices import INDEX_BY_ID
from .migration_rows import valid_news_row, valid_news_rows
from .quotes import current_quotes
from .rumors import checked_assessment, save_claim
from .timeutil import isoformat, parse_datetime, utc_now

RESCORE_WINDOW_HOURS = 48
NEWS_RETENTION_DAYS = 7
_COMMUNITY_PER_SOURCE = 12
_COMMUNITY_PER_COLLECTION = 36
_COMMUNITY_PER_SCORE_BATCH = 6
_FLASH_TERMS = re.compile("并购|收购|业绩预告|停牌|立案|制裁|回购|增减持|增持|减持|重大合同")
_HOT_TOP_SIZE = 10
_LOW_QA = ("COALESCE(json_extract(CASE WHEN json_valid(score_breakdown_json) THEN score_breakdown_json END,"
           "'$.low_information_qa'),0)")
_COMMUNITY_HOT_MIN_IMPACT = 70
_WATCHLIST_FILTER = """EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(news.instruments_json) THEN news.instruments_json END) ref
                     JOIN watchlist w ON w.instrument_id=json_extract(ref.value,'$.instrument_id')
                     WHERE ref.type='object')"""
_VERSIONS = tuple(sorted(CURRENT_MODEL_VERSIONS))
_STALE_VERSION = (
    f"(COALESCE(model_version,'') NOT IN ({','.join('?' for _ in _VERSIONS)})"
    f" AND COALESCE(model_version,'') NOT GLOB 'openai-*/{_PROMPT_VERSION}')"
)
# SQLite bypasses Connection.text_factory when invoking Python callbacks.
def _text_columns(*columns: str) -> str:
    return ",".join(f"CAST({column} AS BLOB)" for column in columns)


def _register_text_function(conn, name, arity, function):
    def decoded(*args):
        return function(*(decode_text(arg) if isinstance(arg, bytes) else arg for arg in args))

    conn.create_function(name, arity, decoded, deterministic=True)


_HAS_CHINESE_TITLE = f"chinese_news_title({_text_columns('title_zh', 'title', 'lang')})"
_FLASH_PRIORITY = f"(source_type='media' AND flash_priority({_text_columns('source_name', 'title', 'summary', 'instrument_hints_json')}))"
_HOT_TOP_SOURCES = _text_columns("source_type", "source_name", "source_url", "published_at", "related_sources_json")
_HOT_TOP_ELIGIBLE = f"eligible_for_hot_top({_HOT_TOP_SOURCES},impact_score)"
_NEEDS_TRANSLATION = f"scored_at IS NOT NULL AND {_HAS_CHINESE_TITLE} IS NULL"
_IMPACT_ORDER = (
    "COALESCE(impact_score,0)*EXP(-0.05776226504666215*"
    "MAX(0,(julianday(?)-julianday(published_at))*24)) DESC,published_at DESC"
)
_HAN = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")
_RUMOR_PREFIX = re.compile(
    r"^(?:(?:传闻|傳聞|网传|網傳|据传|據傳|据称|據稱|据报道|據報道|据知情人士|據知情人士)\s*[:：]\s*)+"
)
_PENDING_TITLE = "英文新闻，中文标题待翻译"
_SOURCE_DISPLAY_NAMES = {
    "Yahoo Finance": "雅虎财经",
    "CNBC Top News": "CNBC",
    "CNBC Technology": "CNBC",
    "CNBC Earnings": "CNBC",
    "WSJ Markets": "华尔街日报",
    "财联社电报": "财联社",
    "东方财富全球快讯": "东方财富",
    "东方财富个股新闻": "东方财富",
    "东方财富公告": "东方财富",
    "东财公告": "东方财富",
    "新浪": "新浪财经",
    "新浪全球快讯": "新浪财经",
    "Google News 港股": "Google News",
    "Google News 中文传闻": "Google News",
    "Google News Rumors": "Google News",
}


def _source_display(source_name: str) -> str:
    if source_name.startswith(("Yahoo Finance ", "Yahoo Finance:")):
        return "雅虎财经"
    if source_name.startswith("Reddit r/"):
        return "Reddit"
    return _SOURCE_DISPLAY_NAMES.get(source_name, source_name)


def _chinese_title(candidate: str | None, original: str, lang: str) -> str | None:
    original_content = _RUMOR_PREFIX.sub("", original)
    if _HAN.search(original_content) and (lang != "en" or not _LATIN.search(original_content)):
        return candidate if candidate and _HAN.search(_RUMOR_PREFIX.sub("", candidate)) else clean_title(original)
    if candidate:
        content = _RUMOR_PREFIX.sub("", candidate)
        if len(_HAN.findall(content)) >= 2 and content != clean_title(original_content):
            return candidate
    return None


def _json(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except json.JSONDecodeError:
        return default


def _eligible_for_hot_top(
    source_type: str, source_name: str, source_url: str | None, published_at: str,
    related_sources: str, impact_score: float | None,
) -> bool:
    if not is_community_source(source_type, source_name):
        return True
    if impact_score is None or impact_score < _COMMUNITY_HOT_MIN_IMPACT:
        return False
    return community_discussion_source_count({
        "source_type": source_type, "source_name": source_name, "source_url": source_url,
        "published_at": published_at, "related_sources_json": related_sources,
    }) >= 2


def _refresh_feed_flags(conn: Connection, news_id: str | None = None) -> None:
    """Cache the two expensive, time-independent parts of the impact ranking."""
    _register_text_function(conn, "chinese_news_title", 3, _chinese_title)
    _register_text_function(conn, "eligible_for_hot_top", 6, _eligible_for_hot_top)
    update = f"""UPDATE news SET feed_pending=({_HAS_CHINESE_TITLE} IS NULL),
        feed_tier=CASE WHEN {_LOW_QA} THEN 2 WHEN {_HOT_TOP_ELIGIBLE} THEN 0 ELSE 1 END
        WHERE scored_at IS NOT NULL AND feed_tier IS NULL AND id=?"""
    if news_id is not None:
        conn.execute(update, (news_id,))
    else:
        rows = conn.execute("SELECT * FROM news WHERE scored_at IS NOT NULL AND feed_tier IS NULL")
        conn.executemany(update, ((row["id"],) for row in valid_news_rows(rows)))


def init_feed_ranking(conn: Connection) -> None:
    # A plain SQLite writer or an older collector can still update news. Its next read
    # uses the live expressions until a normal scoring/translation write fills the flags.
    conn.execute("""CREATE TRIGGER IF NOT EXISTS news_feed_dirty AFTER UPDATE OF
        title,title_zh,lang,score_breakdown_json,source_type,source_name,source_url,published_at,
        related_sources_json,impact_score ON news WHEN OLD.feed_tier IS NOT NULL
        BEGIN UPDATE news SET feed_tier=NULL,feed_pending=NULL WHERE id=NEW.id; END""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_news_feed_dirty ON news(id)
        WHERE scored_at IS NOT NULL AND feed_tier IS NULL""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_news_feed ON news(
        published_at DESC,id,impact_score,feed_tier,feed_pending) WHERE scored_at IS NOT NULL""")
    if not conn.execute("SELECT 1 FROM meta WHERE key='news_feed_ranking_r10'").fetchone():
        _refresh_feed_flags(conn)
        conn.execute("INSERT INTO meta(key,value) VALUES('news_feed_ranking_r10','1')")

    refs = """CASE WHEN json_valid(instruments_json) THEN
        (SELECT json_group_array(json_extract(ref.value,'$.instrument_id')) FROM json_each(instruments_json) ref
         WHERE ref.type='object')
        ELSE json_array() END"""
    markets = """CASE WHEN json_valid(instruments_json) THEN
        (SELECT json_group_array(DISTINCT i.market) FROM json_each(news.instruments_json) ref
         JOIN instruments i ON i.id=json_extract(ref.value,'$.instrument_id')
         WHERE ref.type='object')
        ELSE json_array() END"""
    conn.execute("DROP VIEW IF EXISTS rank_input")
    conn.execute(f"""CREATE VIEW rank_input AS SELECT id,json_array(id,published_at,impact_score,is_rumor,
        {refs},feed_tier,feed_pending,{_WATCHLIST_FILTER},{markets},
        CASE WHEN feed_tier IS NULL THEN json_array(title,title_zh,lang,source_type,source_name,
            source_url,related_sources_json,score_breakdown_json) END,row_valid,rumor_status) AS payload
        FROM news WHERE scored_at IS NOT NULL""")
    if not conn.execute("SELECT 1 FROM news_rank_snapshots WHERE scope='rows'").fetchone():
        for trigger in ("rank_external_writer", "rank_expired_catalog", "rank_publish"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        conn.execute("""UPDATE news_rank_snapshots SET expires_at=? WHERE scope='catalog' AND expires_at='9999'""",
                     (isoformat(utc_now() + timedelta(minutes=30, seconds=1)),))
        conn.execute("INSERT INTO news_rank_snapshots VALUES(lower(hex(randomblob(16))),'rows','[]','9999')")
        conn.execute("INSERT INTO meta VALUES('rank_revision','0')")
        conn.execute("CREATE TABLE rank_dirty(id TEXT PRIMARY KEY) WITHOUT ROWID")
        conn.execute("""CREATE TABLE news_rank_rows(
            id TEXT NOT NULL, since INTEGER NOT NULL, until INTEGER, expires_at TEXT, payload TEXT NOT NULL,
            PRIMARY KEY(id,since)) WITHOUT ROWID""")
        conn.execute("CREATE UNIQUE INDEX rank_live ON news_rank_rows(id) WHERE until IS NULL")
        conn.execute("CREATE INDEX rank_gc ON news_rank_rows(expires_at) WHERE expires_at IS NOT NULL")
        conn.execute("CREATE INDEX rank_unexpired_history ON news_rank_rows(until) WHERE until IS NOT NULL AND expires_at IS NULL")
        # Only the initial conversion needs every scored row. Later publications
        # close/open intervals for dirty IDs in the same transaction as the write.
        conn.execute("INSERT INTO news_rank_rows(id,since,payload) SELECT id,0,payload FROM rank_input")
    for table, update, condition in (
        ("news", "id,scored_at,title,title_zh,lang,score_breakdown_json,source_type,source_name,source_url,"
         "published_at,related_sources_json,impact_score,is_rumor,rumor_status,instruments_json,feed_tier,feed_pending",
         "(NEW.scored_at IS NOT NULL OR OLD.scored_at IS NOT NULL) AND ("
         "NEW.scored_at IS NOT OLD.scored_at OR NEW.title IS NOT OLD.title OR NEW.title_zh IS NOT OLD.title_zh OR "
         "NEW.lang IS NOT OLD.lang OR NEW.score_breakdown_json IS NOT OLD.score_breakdown_json OR "
         "NEW.source_type IS NOT OLD.source_type OR NEW.source_name IS NOT OLD.source_name OR "
         "NEW.source_url IS NOT OLD.source_url OR NEW.published_at IS NOT OLD.published_at OR "
         "NEW.related_sources_json IS NOT OLD.related_sources_json OR NEW.impact_score IS NOT OLD.impact_score OR "
         "NEW.is_rumor IS NOT OLD.is_rumor OR NEW.rumor_status IS NOT OLD.rumor_status OR "
         "NEW.instruments_json IS NOT OLD.instruments_json OR NEW.feed_tier IS NOT OLD.feed_tier OR "
         "NEW.feed_pending IS NOT OLD.feed_pending)"),
        ("watchlist", "instrument_id", "NEW.instrument_id IS NOT OLD.instrument_id"),
        ("instruments", "id,market", "NEW.id IS NOT OLD.id OR NEW.market IS NOT OLD.market"),
    ):
        for op, event, guard in (("insert", "INSERT", "NEW.scored_at IS NOT NULL" if table == "news" else "1"),
                                 ("delete", "DELETE", "OLD.scored_at IS NOT NULL" if table == "news" else "1"),
                                 ("update", f"UPDATE OF {update}", condition)):
            column = "instrument_id" if table == "watchlist" else "id"
            sides = {"insert": ("NEW",), "delete": ("OLD",), "update": ("OLD", "NEW")}[op]
            keys = [f"{side}.{column}" for side in sides]
            if table == "news":
                affected = "VALUES " + ",".join(f"({key})" for key in keys)
            else:
                affected = f"""SELECT news.id FROM news,json_each(CASE WHEN json_valid(news.instruments_json) THEN news.instruments_json END) ref
                    WHERE scored_at IS NOT NULL AND ref.type='object' AND json_extract(ref.value,'$.instrument_id') IN ({','.join(keys)})"""
            conn.execute(f"DROP TRIGGER IF EXISTS rank_{table}_{op}")
            conn.execute(f"""CREATE TRIGGER rank_{table}_{op} AFTER {event} ON {table}
                WHEN {guard} BEGIN
                    INSERT INTO rank_dirty {affected} ON CONFLICT DO NOTHING;
                    INSERT INTO meta SELECT 'rank_inputs_dirty',strftime('%Y-%m-%dT%H:%M:%fZ','now')
                        WHERE EXISTS (SELECT 1 FROM rank_dirty) ON CONFLICT DO NOTHING;
                END""")
    # Connections opened by Database coalesce a batch; a plain SQLite writer
    # publishes in its own transaction through the same trigger.
    for trigger in ("rank_external_writer", "rank_expired_catalog", "rank_expired_rows", "rank_publish"):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS rank_external_writer AFTER INSERT ON meta
        WHEN NEW.key='rank_inputs_dirty' AND NOT EXISTS (
            SELECT 1 FROM pragma_function_list WHERE name='rank_publish_at_commit')
        BEGIN DELETE FROM meta WHERE key=NEW.key; END""")
    conn.execute("""CREATE TRIGGER rank_expired_rows AFTER UPDATE OF expires_at ON news_rank_snapshots
        WHEN OLD.scope='rows' AND NEW.expires_at<>'9999' BEGIN
        UPDATE news_rank_snapshots SET expires_at='9999',version=lower(hex(randomblob(16))) WHERE scope='rows'; END""")
    revision = "(SELECT CAST(value AS INTEGER) FROM meta WHERE key='rank_revision')"
    # A plain SQLite transaction can hold its write lock after running its triggers.
    # Start its history retention clock when an application writer can see the commit.
    conn.execute(f"""CREATE TRIGGER rank_publish AFTER DELETE ON meta
        WHEN OLD.key='rank_inputs_dirty' BEGIN
            UPDATE meta SET value=value+1 WHERE key='rank_revision';
            UPDATE news_rank_rows SET until={revision}
                WHERE id IN (SELECT id FROM rank_dirty) AND until IS NULL;
            INSERT INTO news_rank_rows(id,since,payload)
                SELECT id,{revision},payload FROM rank_input WHERE id IN (SELECT id FROM rank_dirty);
            DELETE FROM rank_dirty;
            UPDATE news_rank_rows SET expires_at=strftime('%Y-%m-%dT%H:%M:%fZ',OLD.value,'+30 minutes','+1 second')
                WHERE until IS NOT NULL AND expires_at IS NULL
                AND EXISTS (SELECT 1 FROM pragma_function_list WHERE name='rank_publish_at_commit');
            DELETE FROM news_rank_rows WHERE expires_at<=OLD.value;
            DELETE FROM news_rank_snapshots WHERE scope<>'rows' AND expires_at<=OLD.value;
        END""")


def _rescore_filter(include_llm_pending: bool) -> tuple[str, tuple]:
    now = utc_now()
    version_filter = f"(published_at>=? AND {_STALE_VERSION})"
    params = (isoformat(now - timedelta(hours=RESCORE_WINDOW_HOURS)), *_VERSIONS)
    if include_llm_pending:
        version_filter += " OR (llm_pending=1 AND published_at>=?)"
        params += (isoformat(now - timedelta(days=NEWS_RETENTION_DAYS)),)
    return f"scored_at IS NOT NULL AND ({version_filter})", params


def invalidate_summary_corroboration(conn: Connection) -> None:
    rows = valid_news_rows(conn.execute("SELECT * FROM news WHERE scored_at IS NOT NULL"))
    affected = [(row["id"],) for row in rows if corroboration_count(NewsStore.raw_from_row(row).summary)]
    conn.executemany("""UPDATE news SET scored_at=NULL,model_version=NULL,impact_score=NULL,
                        verification_status=NULL,credibility=NULL,score_breakdown_json=NULL WHERE id=?""", affected)


def migrate_impact_caps(conn: Connection, *, qa_only: bool = False) -> int:
    changed = 0
    at = isoformat(utc_now()).rstrip("Z")
    for row in valid_news_rows(conn.execute("SELECT * FROM news WHERE scored_at IS NOT NULL AND impact_score IS NOT NULL")):
        raw = NewsStore.raw_from_row(row)
        breakdown = _json(row["score_breakdown_json"], {}) or {}
        qa = low_information_qa(raw.title, raw.summary)
        quote = not qa_only and market_context(raw, has_direct=False)[0]
        if not (quote or qa):
            continue
        old_flags = breakdown.copy()
        if quote:
            breakdown["quote_only"] = True
        if qa:
            breakdown["low_information_qa"] = True
        cap = QUOTE_MAX_SCORE if breakdown.get("quote_only") else INVESTOR_QA_MAX_SCORE
        score = min(row["impact_score"], cap)
        if score == row["impact_score"] and breakdown == old_flags:
            continue
        if score < row["impact_score"]:
            # Record the change at upgrade time. The normal trigger would date it to the old score.
            conn.execute("INSERT INTO news_impact_changes(news_id,changed_at,before_score,after_score) VALUES(?,?,?,?)",
                         (raw.id, at, row["impact_score"], score))
            changed += 1
        conn.execute("UPDATE news SET impact_score=?,score_breakdown_json=? WHERE id=?",
                     (score, json.dumps(breakdown), raw.id))
    return changed


def repair_forecast_caps(conn: Connection) -> int:
    # Apply the current ceiling to historical explanations before repairing
    # legacy false positives. R11 installations have already run the older rule.
    migrate_impact_caps(conn, qa_only=True)
    changed = 0
    at = isoformat(utc_now()).rstrip("Z")
    for row in valid_news_rows(conn.execute(f"SELECT * FROM news WHERE scored_at IS NOT NULL AND {_LOW_QA}")):
        raw = NewsStore.raw_from_row(row)
        if low_information_qa(raw.title, raw.summary):
            continue
        flags = json.loads(row["score_breakdown_json"])
        flags["low_information_qa"] = False
        score = row["impact_score"]
        reaction_at = row["reaction_at"]
        if score == INVESTOR_QA_MAX_SCORE:
            # R11 archived the original score before the migration applied the cap.
            archive = conn.execute("""SELECT impact_score FROM news_score_history
                WHERE news_id=? AND scored_at=? AND NOT COALESCE(
                    json_extract(CASE WHEN json_valid(score_breakdown_json) THEN score_breakdown_json END,'$.low_information_qa'),0)""",
                (raw.id, row["scored_at"])).fetchone()
            if archive and not reaction_at:
                score = archive[0]
            else:
                # Scores born capped have no uncapped archive. Rebuild the initial
                # score from the stored inputs; the normal quote pass updates reaction.
                result = NewsStore.score_from_row(row)
                flags["reaction"] = reaction_at = None
                parts = replace(result.breakdown, low_information_qa=False, reaction=None)
                score = impact_score(parts, has_instruments=bool(result.instruments))
        if score != row["impact_score"]:
            conn.execute("INSERT INTO news_impact_changes(news_id,changed_at,before_score,after_score) VALUES(?,?,?,?)",
                         (raw.id, at, row["impact_score"], score))
        conn.execute("UPDATE news SET impact_score=?,score_breakdown_json=?,reaction_at=? WHERE id=?",
                     (score, json.dumps(flags), reaction_at, raw.id))
        changed += 1
    _refresh_feed_flags(conn)
    return changed


@dataclass(frozen=True)
class NewsFilters:
    hours: int = 24
    market: str | None = None
    instrument_id: str | None = None
    watchlist_only: bool = False
    include_rumors: bool = True
    min_impact: float | None = None

    def sql(self, now: datetime, *, catalog: bool = False) -> tuple[str, list]:
        cutoff = isoformat(now - timedelta(hours=self.hours))
        clauses = ["coalesce(news.row_valid,1)=1", "scored_at IS NOT NULL", "published_at>=?"]
        params: list[Any] = [cutoff]
        ref_id = "json_extract(ref.value,'$.instrument_id')"
        if self.instrument_id:
            clauses.append("? IN (SELECT value FROM json_each(refs))" if catalog else
                           f"EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(news.instruments_json) THEN news.instruments_json END) ref WHERE ref.type='object' AND {ref_id}=?)")
            params.append(self.instrument_id)
        if self.watchlist_only:
            clauses.append("watched" if catalog else _WATCHLIST_FILTER)
        if self.market:
            clauses.append("? IN (SELECT value FROM json_each(markets))" if catalog else
                f"EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(news.instruments_json) THEN news.instruments_json END) ref "
                f"JOIN instruments i ON i.id={ref_id} WHERE ref.type='object' AND i.market=?)"
            )
            params.append(self.market)
        if not self.include_rumors:
            clauses.append("COALESCE(is_rumor,0)=0 AND rumor_status IS NOT 'unverified'")
        if self.min_impact is not None:
            clauses.append("impact_score>=?")
            params.append(self.min_impact)
        return " AND ".join(clauses), params


def _rank_fields(conn: Connection, catalog: bool) -> tuple[str, str]:
    if catalog or conn.execute("""SELECT 1 FROM news INDEXED BY idx_news_feed_dirty
        WHERE scored_at IS NOT NULL AND feed_tier IS NULL LIMIT 1""").fetchone():
        _register_text_function(conn, "chinese_news_title", 3, _chinese_title)
        _register_text_function(conn, "eligible_for_hot_top", 6, _eligible_for_hot_top)
        tier = f"coalesce(feed_tier,CASE WHEN {_LOW_QA} THEN 2 WHEN {_HOT_TOP_ELIGIBLE} THEN 0 ELSE 1 END)"
        pending = f"coalesce(feed_pending,({_HAS_CHINESE_TITLE} IS NULL))"
        return tier, pending
    return "feed_tier", "feed_pending"


def _impact_ids(conn: Connection, where: str, params: list, now: datetime, catalog: str | int | None = None) -> list[str]:
    prefix = ""
    tier, pending = _rank_fields(conn, catalog is not None)
    if catalog is not None:
        if isinstance(catalog, int):
            source = "(SELECT payload AS value FROM news_rank_rows WHERE since<=? AND (until IS NULL OR until>?))"
            params = [catalog, catalog, *params]
        else:
            source = "json_each(?)"
            params = [catalog, *params]
        prefix = f"""WITH news AS (SELECT value->>0 AS id,value->>1 AS published_at,value->>2 AS impact_score,
            value->>3 AS is_rumor,value->>4 AS refs,value->>5 AS feed_tier,value->>6 AS feed_pending,
            value->>7 AS watched,value->>8 AS markets,1 AS scored_at,value->>'$[9][0]' AS title,
            value->>'$[9][1]' AS title_zh,value->>'$[9][2]' AS lang,value->>'$[9][3]' AS source_type,
            value->>'$[9][4]' AS source_name,value->>'$[9][5]' AS source_url,
            value->>'$[9][6]' AS related_sources_json,value->>'$[9][7]' AS score_breakdown_json,
            coalesce(value->>10,1) AS row_valid,value->>11 AS rumor_status FROM {source}) """
    order = f"{pending},{_IMPACT_ORDER},id"
    stamp = isoformat(now)
    protected = [row[0] for row in conn.execute(
        prefix + f"SELECT id FROM news WHERE {where} AND {tier}<2 ORDER BY {tier},{order} LIMIT ?",
        (*params, stamp, _HOT_TOP_SIZE))]
    remaining = conn.execute(
        prefix + f"""SELECT id FROM news WHERE {where} AND id NOT IN (SELECT value FROM json_each(?))
            ORDER BY ({tier}=2),{order}""", (*params, json.dumps(protected), stamp))
    return protected + [row[0] for row in remaining]


def _rows_by_id(conn: Connection, ids: list[str]) -> list[dict]:
    rows = conn.execute("SELECT news.* FROM json_each(?) page JOIN news ON news.id=page.value ORDER BY page.key",
                        (json.dumps(ids),))
    return [dict(row) for row in rows]


class InvalidNewsCursor(ValueError):
    pass


def _rank_version(rowid: int, micros: int, version: str, scope: str) -> str:
    # Keep the 24-character r15 envelope. Binding the issue time and filters
    # lets all readers share a writer's version without renewing its lifetime.
    header = struct.pack(">IQ", rowid, micros)
    check = hashlib.sha256(header + version.encode() + scope.encode()).digest()[:6]
    return base64.urlsafe_b64encode(header + check).decode()


class NewsStore:
    def __init__(self, db: Database, *, rumor_verdict_alerts: bool = False):
        self.db = db
        self.rumor_verdict_alerts = rumor_verdict_alerts

    def purge(self) -> None:
        cutoff = isoformat(utc_now() - timedelta(days=NEWS_RETENTION_DAYS))
        with self.db.connect() as conn:
            conn.execute("DELETE FROM news WHERE published_at<?", (cutoff,))

    def add_many(self, items: Iterable[RawNews]) -> tuple[int, int]:
        sorted_items = sorted(items, key=lambda item: item.published_at, reverse=True)
        prioritized = [item for item in sorted_items if item.instrument_hints][:120]
        prioritized_ids = {item.id for item in prioritized}
        per_source: Counter[str] = Counter()
        remaining = _COMMUNITY_PER_COLLECTION
        for item in sorted_items:
            if not remaining:
                break
            if (item.id not in prioritized_ids and is_community_source(item.source_type, item.source_name)
                    and per_source[item.source_name] < _COMMUNITY_PER_SOURCE):
                prioritized.append(item)
                prioritized_ids.add(item.id)
                per_source[item.source_name] += 1
                remaining -= 1
        latest = prioritized + [item for item in sorted_items if item.id not in prioritized_ids][:300 - len(prioritized)]
        latest.sort(key=lambda item: item.published_at, reverse=True)
        ordered = list(reversed(latest))
        added = duplicates = 0
        with self.db.connect() as conn:
            matcher = EventMatcher.from_connection(conn)
            conn.execute("BEGIN IMMEDIATE")
            known_posts: set[tuple[str, str]] = set()
            if any(is_community_source(item.source_type, item.source_name) for item in ordered):
                known_posts = {
                    (row["name"], row["url"]) for row in conn.execute("""
                        SELECT json_extract(source.value,'$.source_name') AS name,
                               json_extract(source.value,'$.source_url') AS url
                        FROM news, json_each(CASE WHEN json_valid(related_sources_json) THEN related_sources_json END) AS source
                        WHERE source.type='object' AND (json_extract(source.value,'$.source_type')='social'
                            OR json_extract(source.value,'$.source_name') LIKE 'Reddit r/%')
                    """) if row["name"] and row["url"]
                }
            for item in ordered:
                title_norm = normalize_title(item.title)
                if not title_norm:
                    continue
                community = is_community_source(item.source_type, item.source_name)
                post_key = (item.source_name, item.source_url)
                if ((community and post_key in known_posts)
                        or conn.execute("""SELECT 1 FROM news WHERE id=?
                            UNION ALL SELECT 1 FROM news_event_aliases a JOIN news n ON n.id=a.event_id
                            WHERE a.news_id=? LIMIT 1""", (item.id, item.id)).fetchone()):
                    duplicates += 1
                    continue
                summary = "" if community else item.summary
                title = item.title
                if item.source_type == "media" and item.source_name in FLASH_URLS and item.lang == "zh":
                    title, summary = split_flash_title(item.title, summary)
                display_summary = clean_summary(title, summary) if item.lang == "zh" and not community else summary
                original = item.title if title != item.title or item.lang == "en" else None
                published = isoformat(item.published_at)
                rumor = community or source_assessment(item)[0]
                conn.execute(
                    """INSERT INTO news
                    (id,title,title_original,title_norm,summary,summary_original,source_name,source_type,source_url,author,published_at,created_at,lang,instrument_hints_json,
                     rumor_status,rumor_status_at,rumor_started_at,rumor_claim,filing_issuer_ids_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item.id, title, original, title_norm,
                        display_summary, summary if display_summary != summary else None,
                        item.source_name, "social" if community else item.source_type, item.source_url,
                        None if community else item.author,
                        published, isoformat(utc_now()), item.lang,
                        json.dumps(item.instrument_hints, ensure_ascii=False),
                        "unverified" if rumor else None, published if rumor else None,
                        published if rumor else None, (normalize_claim(title) or title) if rumor else None,
                        json.dumps(item.filing_hints) if item.source_type == "official" else None,
                    ),
                )
                if community and item.source_url:
                    known_posts.add((item.source_name, item.source_url))
                event = matcher.business_event(item.title, summary or "") if not community else None
                window = event.window if event else CLUSTER_WINDOW
                lower = isoformat(item.published_at - window)
                upper = isoformat(item.published_at + window)
                candidates = conn.execute(
                    "SELECT * FROM news WHERE published_at BETWEEN ? AND ? ORDER BY published_at,id",
                    (lower, upper),
                ).fetchall()
                inserted = next(row for row in candidates if row["id"] == item.id)
                cluster = [
                    row for row in candidates if (row["row_valid"] == 1 or valid_news_row(row))
                    and can_cluster_before_scoring(inserted, row) and matcher.same_event(
                        item.title, cluster_title(row), item.published_at, parse_datetime(row["published_at"]),
                        left_summary=summary or "", right_summary=row["summary_original"] or row["summary"] or "",
                        community=community or is_community_source(row["source_type"], row["source_name"]),
                    )
                ]
                if event and len(cluster) > 1:
                    anchor = next(row for row in cluster if row["id"] == item.id)
                    compatible = [anchor]
                    for row in cluster:
                        if row["id"] != item.id and all(
                            matcher.business_rows_compatible(row, other) for other in compatible
                        ):
                            compatible.append(row)
                    cluster = sorted(compatible, key=lambda row: (row["published_at"], row["id"]))
                if len(cluster) == 1:
                    peer = flash_reprint(conn, cluster[0], matcher)
                    if peer is not None and valid_news_row(peer) and can_cluster_before_scoring(inserted, peer):
                        cluster.append(peer)
                if len(cluster) > 1:
                    primary_id = merge_cluster(conn, cluster, matcher=matcher)
                    _refresh_feed_flags(conn, primary_id)
                    duplicates += 1
                else:
                    added += 1
        return added, duplicates

    def _register_flash_priority(self, conn: Connection) -> None:
        watch = [row["instrument"] for row in self.db.list_watchlist()]
        ids = {item["id"] for item in watch}
        matcher = EntityMatcher([InstrumentLite(item["id"], item["symbol"], item["market"], item["name_zh"],
                                               item["name_en"], item["aliases"]) for item in watch])

        def priority(source: str, title: str, summary: str, hints: str) -> int:
            if source not in FLASH_URLS:
                return 0
            text = title + " " + summary
            return int(bool(_FLASH_TERMS.search(text) or ids.intersection(_json(hints, [])) or matcher.mentioned_ids(text)))

        _register_text_function(conn, "flash_priority", 4, priority)

    def unscored(self, limit: int = 24) -> list[RawNews]:
        with self.db.news_snapshot() as conn:
            self._register_flash_priority(conn)
            rows = conn.execute(
                f"""WITH pending AS (
                     SELECT *,model_version IS NULL AS fresh,
                         {_FLASH_PRIORITY} AS urgent,
                         row_number() OVER (PARTITION BY model_version IS NULL,source_type
                                            ORDER BY published_at DESC,id) AS source_rank
                     FROM news WHERE scored_at IS NULL AND coalesce(row_valid,1)=1
                   ) SELECT * FROM pending ORDER BY fresh DESC,urgent DESC,
                     (source_type='social' AND source_rank<=?) DESC,published_at DESC,id LIMIT ?""",
                (min(_COMMUNITY_PER_SCORE_BATCH, limit // 4), limit),
            ).fetchall()
        # The community reservation affects admission, while the admitted batch retains chronological priority.
        rows.sort(key=lambda row: (row["fresh"], row["urgent"], row["published_at"]), reverse=True)
        return [self.raw_from_row(row) for row in rows]

    def stale(self, limit: int = 12, *, include_llm_pending: bool = False) -> list[RawNews]:
        where, params = _rescore_filter(include_llm_pending)
        with self.db.news_snapshot() as conn:
            self._register_flash_priority(conn)
            rows = conn.execute(f"""SELECT * FROM news WHERE coalesce(row_valid,1)=1 AND {where}
                ORDER BY llm_attempted_at, {_FLASH_PRIORITY} DESC,
                         COALESCE(impact_score,0) DESC, published_at DESC,id LIMIT ?""", (*params, limit)).fetchall()
        return [self.raw_from_row(row) for row in rows]

    def rescore_count(self, *, include_llm_pending: bool = False) -> int:
        where, params = _rescore_filter(include_llm_pending)
        with self.db.news_snapshot() as conn:
            return int(conn.execute(f"SELECT COUNT(*) FROM news WHERE coalesce(row_valid,1)=1 AND {where}", params).fetchone()[0])

    @contextmanager
    def _translation_connection(self, *, snapshot=False) -> Iterator[Connection]:
        with (self.db.news_snapshot() if snapshot else self.db.connect()) as conn:
            _register_text_function(conn, "chinese_news_title", 3, _chinese_title)
            yield conn

    def pending_translations(self, limit: int = 12) -> list[dict[str, Any]]:
        now = utc_now()
        cutoff = isoformat(now - timedelta(days=NEWS_RETENTION_DAYS))
        with self._translation_connection(snapshot=True) as conn:
            rows = conn.execute(
                f"SELECT * FROM news WHERE coalesce(row_valid,1)=1 AND published_at>=? AND {_NEEDS_TRANSLATION} "
                f"ORDER BY translation_attempted_at,{_IMPACT_ORDER},id LIMIT ?",
                (cutoff, isoformat(now), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def translation_count(self) -> int:
        cutoff = isoformat(utc_now() - timedelta(days=NEWS_RETENTION_DAYS))
        with self._translation_connection(snapshot=True) as conn:
            return int(conn.execute(
                f"SELECT COUNT(*) FROM news WHERE coalesce(row_valid,1)=1 AND published_at>=? AND {_NEEDS_TRANSLATION}", (cutoff,),
            ).fetchone()[0])

    def claim_llm_rescore_slot(self, interval_seconds: int) -> bool:
        return self._claim_job_slot("last_llm_rescore_at", interval_seconds)

    def claim_translation_slot(self, interval_seconds: int) -> bool:
        return self._claim_job_slot("last_translation_at", interval_seconds)

    def _claim_job_slot(self, key: str, interval_seconds: int) -> bool:
        now = utc_now()
        with self.db.connect() as conn:
            slot = conn.execute(
                """INSERT INTO meta(key,value) VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE meta.value<=?""",
                (key, isoformat(now), isoformat(now - timedelta(seconds=interval_seconds))),
            )
            return bool(slot.rowcount)

    def apply_translations(self, batch: list[dict[str, Any]], translations: dict[str, tuple[str, str]]) -> int:
        now = isoformat(utc_now())
        saved = 0
        guard = f"WHERE id=? AND scored_at=? AND title=? AND {_NEEDS_TRANSLATION}"
        with self._translation_connection() as conn:
            for row in batch:
                title, reason = translations.get(row["id"], ("", ""))
                expected = (row["id"], row["scored_at"], row["title"])
                if not _chinese_title(title, row["title"], row["lang"]):
                    conn.execute(f"UPDATE news SET translation_attempted_at=? {guard}", (now, *expected))
                    continue
                if row["is_rumor"] and not title.startswith(("传闻", "据传", "据报道", "据知情人士", "网传")):
                    title = f"传闻：{title}"[:400]
                if row["is_rumor"] and (row["reason"] == COMMUNITY_DISCUSSION_REASON
                        or is_community_source(row["source_type"], row["source_name"])):
                    reason = row["reason"]
                saved += conn.execute(
                    "UPDATE news SET translation_attempted_at=?,title_original=COALESCE(title_original,title),"
                    f"title_zh=?,reason=? {guard}",
                    (now, title, reason, *expected),
                ).rowcount
                _refresh_feed_flags(conn, row["id"])
        return saved

    @staticmethod
    def raw_from_row(row: Any) -> RawNews:
        community = is_community_source(row["source_type"], row["source_name"])
        summary = "" if community else row["cluster_scoring_summary"] or row["summary_original"] or row["summary"] or ""
        if row["source_type"] == "media" and row["source_name"] in FLASH_URLS and row["lang"] == "zh":
            summary = scoring_summary(row["title_original"], row["title"], summary)
        return RawNews(
            id=row["id"], title=row["title"], summary=summary, source_name=row["source_name"],
            published_at=parse_datetime(row["published_at"]), source_type="social" if community else row["source_type"],
            lang=row["lang"], source_url=row["source_url"], author=None if community else row["author"],
            instrument_hints=_json(row["instrument_hints_json"], []),
            filing_issuer_ids=_json(row["filing_issuer_ids_json"], []) if row["source_type"] == "official" else None,
            community_discussions=community_discussion_count(row),
            corroborating_sources=corroborating_source_count(row),
            rumor_resolution=row["rumor_status"] if row["rumor_status"] in ("confirmed", "denied", "unverified") else None,
        )

    def recent_titles(self, hours: int = 6, *, before: datetime | None = None) -> list[str]:
        reference = before or utc_now()
        cutoff = isoformat(reference - timedelta(hours=hours))
        upper = " AND published_at<?" if before is not None else ""
        params = (cutoff, isoformat(before)) if before is not None else (cutoff,)
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT COALESCE(title_zh,title) AS title FROM news WHERE scored_at IS NOT NULL AND published_at>=?"
                f"{upper} ORDER BY published_at DESC",
                params,
            ).fetchall()
            return [row["title"] for row in rows]

    def save_score(
        self, result: ScoreResult, *, source_item: RawNews | None = None, require_stale: bool = False,
        llm_pending: bool = False, include_llm_pending: bool = False,
    ) -> bool:
        guard, version_params = "", ()
        if require_stale:
            where, version_params = _rescore_filter(include_llm_pending)
            guard = f" AND {where}"
        elif source_item is not None:
            guard = " AND scored_at IS NULL"
        with self.db.connect() as conn:
            # Collection may replace a representative or add corroboration while a CLI is running.
            conn.execute("BEGIN IMMEDIATE")
            stored = conn.execute("SELECT * FROM news WHERE id=?", (result.news_id,)).fetchone()
            if stored is None or not valid_news_row(stored):
                return False
            if source_item is not None and self.raw_from_row(stored) != source_item:
                return False
            if require_stale and stored["llm_pending"] and result.model_version == stored["model_version"]:
                conn.execute("UPDATE news SET llm_attempted_at=? WHERE id=?", (isoformat(utc_now()), result.news_id))
                return False
            title = (
                _chinese_title(result.title_zh, stored["title"], stored["lang"])
                or _chinese_title(stored["title_zh"], stored["title"], stored["lang"])
                or result.title_zh
            )
            now = isoformat(utc_now())
            assessment, verdict, variants = checked_assessment(conn, result, stored)
            needs_tracking = stored["rumor_started_at"] or getattr(result.claim_assessment, "claim", None)
            if needs_tracking and not verdict and not result.is_rumor:
                # The scorer may have seen a combined cluster summary. Only the
                # primary's own evidence can remove the tracked rumor discount.
                raw = replace(self.raw_from_row(stored), rumor_resolution="unverified")
                _, verification, credibility, weight = source_assessment(raw)
                parts = replace(result.breakdown, source_cred=weight, direct_fundamental=False)
                reason, analysis = rumor_text(result.signal, result.event_type, community_discussions=raw.community_discussions)
                result = replace(result, is_rumor=True, verification_status=verification, credibility=credibility,
                                 reason=reason, analysis=analysis, breakdown=parts,
                                 impact_score=impact_score(parts, has_instruments=bool(result.instruments)))
            forbidden = ("买入", "卖出", "目标价", "稳赚")
            reason = result.reason if not any(word in result.reason for word in forbidden) else "仅标注公开信息影响，方向仍不确定"
            analysis = result.analysis if not any(word in result.analysis for word in forbidden) else "分析仅基于公开信息，实际影响仍不确定。"
            credibility = result.credibility if result.credibility is not None else 30 if result.is_rumor else None
            updated = conn.execute(
                """UPDATE news SET scored_at=?,title_zh=?,signal=?,reason=?,analysis=?,instruments_json=?,
                is_rumor=?,verification_status=?,credibility=?,sentiment=?,impact_score=?,model_version=?,event_type=?,score_breakdown_json=?,
                reaction_at=NULL,llm_pending=?,llm_attempted_at=NULL
                WHERE id=?""" + guard,
                (
                    now, title, result.signal, reason[:40], analysis,
                    json.dumps([ref.__dict__ for ref in result.instruments], ensure_ascii=False),
                    int(result.is_rumor), result.verification_status, credibility, result.sentiment,
                    max(0, min(100, result.impact_score)), result.model_version, result.event_type,
                    json.dumps(result.breakdown.__dict__), llm_pending,
                    result.news_id, *version_params,
                ),
            )
            if updated.rowcount:
                primary = save_claim(conn, stored, assessment, verdict, variants, result.is_rumor, now.rstrip("Z"),
                                     verdict_alerts=self.rumor_verdict_alerts)
                _refresh_feed_flags(conn, primary)
            return bool(updated.rowcount)

    @staticmethod
    def save_reaction(conn: Connection, result: ScoreResult, scored_at: str, now: datetime,
                      trade_time: str | None = None) -> None:
        last_change = conn.execute("SELECT coalesce(max(seq),0) FROM news_impact_changes").fetchone()[0]
        updated = conn.execute(
            "UPDATE news SET reaction_at=?,impact_score=?,score_breakdown_json=? WHERE id=? AND scored_at=? AND model_version=?",
            (isoformat(now), result.impact_score, json.dumps(result.breakdown.__dict__),
             result.news_id, scored_at, result.model_version),
        )
        if updated.rowcount:
            if trade_time:
                conn.execute("UPDATE news_impact_changes SET trade_time=? WHERE news_id=? AND seq>?",
                             (trade_time, result.news_id, last_change))
            _refresh_feed_flags(conn, result.news_id)

    def recent_instrument_hints(self, hours: int) -> set[str]:
        with self.db.connect() as conn:
            rows = conn.execute("""SELECT DISTINCT hint.value FROM news, json_each(instrument_hints_json) hint
                WHERE published_at>=? AND hint.type='text'""", (isoformat(utc_now() - timedelta(hours=hours)),))
            return {row[0] for row in rows}

    def recent_scored(self, hours: int = 24) -> list[dict[str, Any]]:
        cutoff = isoformat(utc_now() - timedelta(hours=hours))
        with self.db.news_snapshot() as conn:
            rows = conn.execute(
                "SELECT * FROM news WHERE coalesce(row_valid,1)=1 AND scored_at IS NOT NULL AND published_at>=? ORDER BY published_at DESC",
                (cutoff,),
            ).fetchall()
            return [dict(row) for row in rows]

    @staticmethod
    def score_from_row(row: dict[str, Any]) -> ScoreResult:
        breakdown = _json(row["score_breakdown_json"], {})
        return ScoreResult(
            news_id=row["id"], title_zh=row["title_zh"] or row["title"], signal=row["signal"],
            reason=row["reason"], analysis=row["analysis"] or "",
            instruments=[InstrumentRef(**ref) for ref in _json(row["instruments_json"], [])],
            is_rumor=bool(row["is_rumor"]), verification_status=row["verification_status"],
            credibility=row["credibility"], sentiment=row["sentiment"] or 0,
            breakdown=ScoreBreakdown(
                sentiment_strength=breakdown.get("sentiment_strength", 0),
                novelty=breakdown.get("novelty", 0), source_cred=breakdown.get("source_cred", 0),
                reaction=breakdown.get("reaction"), recency=breakdown.get("recency", 0),
                quote_only=breakdown.get("quote_only", False),
                direct_fundamental=breakdown.get("direct_fundamental", False),
                low_information_qa=breakdown.get("low_information_qa", False),
            ),
            impact_score=row["impact_score"], model_version=row["model_version"] or "unknown",
            event_type=row["event_type"],
        )

    def list_news(
        self,
        hours: int = 24,
        sort: str = "impact",
        limit: int = 20,
        offset: int = 0,
        market: str | None = None,
        instrument_id: str | None = None,
        watchlist_only: bool = False,
        include_rumors: bool = True,
        min_impact: float | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        now = utc_now()
        filters = NewsFilters(hours, market, instrument_id, watchlist_only, include_rumors, min_impact)
        where, params = filters.sql(now)
        with self._translation_connection(snapshot=True) as conn:
            if sort == "time":
                total = conn.execute(f"SELECT count(*) FROM news WHERE {where}", params).fetchone()[0]
                rows = conn.execute(f"SELECT * FROM news WHERE {where} ORDER BY published_at DESC,id LIMIT ? OFFSET ?",
                                    (*params, limit, offset))
                return [dict(row) for row in rows], total
            ids = _impact_ids(conn, where, params, now)
            return _rows_by_id(conn, ids[offset:offset + limit]), len(ids)

    def impact_page(self, filters: NewsFilters, limit: int, offset: int,
                    version: str | None) -> tuple[list[dict], str | None]:
        now = utc_now()
        where, params = filters.sql(now)
        scope = json.dumps(astuple(filters))
        with self._translation_connection(snapshot=True) as conn:
            state = conn.execute("""SELECT version,CAST(meta.value AS INTEGER) AS revision
                FROM news_rank_snapshots,meta WHERE scope='rows' AND meta.key='rank_revision'""").fetchone()
            if version:
                # r15 cursors already in SQLite retain their original order and expiry.
                legacy = conn.execute("""SELECT ids FROM news_rank_snapshots
                    WHERE version=? AND scope=? AND expires_at>?""", (version, scope, isoformat(now))).fetchone()
                if legacy:
                    payload = legacy[0]
                else:
                    try:
                        rowid, micros, _ = struct.unpack(">IQ6s", base64.urlsafe_b64decode(version))
                        issued = datetime.fromtimestamp(micros / 1_000_000, tz=now.tzinfo)
                    except (ValueError, OSError, OverflowError, struct.error):
                        raise InvalidNewsCursor
                    if not issued <= now < issued + timedelta(minutes=30):
                        raise InvalidNewsCursor
                    if version == _rank_version(rowid, micros, state["version"], scope):
                        catalog = rowid
                    else:
                        old = conn.execute("""SELECT version,ids FROM news_rank_snapshots
                            WHERE rowid=? AND scope='catalog' AND expires_at>?""", (rowid, isoformat(now))).fetchone()
                        if not old or version != _rank_version(rowid, micros, old["version"], scope):
                            raise InvalidNewsCursor
                        catalog = old["ids"]
                    old_where, old_params = filters.sql(issued, catalog=True)
                    payload = json.dumps(_impact_ids(conn, old_where, old_params, issued, catalog))
                # Page positions refer to the original order. Recheck filters to skip
                # removed members and fill the page from the remaining snapshot IDs.
                found = conn.execute(f"""SELECT page.key AS position,news.* FROM json_each(?) page
                    JOIN news ON news.id=page.value WHERE page.key>=? AND {where}
                    ORDER BY page.key LIMIT ?""", (payload, offset, *params, limit + 1)).fetchall()
                cursor = f"{version}.{found[-1]['position']}" if len(found) > limit else None
                return [dict(row) for row in found[:limit]], cursor

            ids = _impact_ids(conn, where, params, now)
            end = offset + limit
            rows = _rows_by_id(conn, ids[offset:end])
            if end >= len(ids):
                return rows, None
            version = _rank_version(state["revision"], round(now.timestamp() * 1_000_000), state["version"], scope)
            return rows, f"{version}.{end}"

    def alerts(self, since: datetime, min_impact: float, watchlist_only: bool,
               after: tuple[str, str] | None = None) -> tuple[list[dict], str | None]:
        watch_filter = " AND " + _WATCHLIST_FILTER if watchlist_only else ""
        page_filter = " AND (events.stamp,news.id)>(?,?)" if after else ""
        with self.db.news_snapshot() as conn:
            # GROUP BY otherwise makes SQLite scan the per-news index, including changes before the poll window.
            rows = conn.execute(f"""WITH triggers AS (
                SELECT news_id,changed_at AS stamp,
                    CASE WHEN before_score IS NULL THEN 'new' ELSE 'score_up' END AS reason,0 AS resolution,seq
                FROM news_impact_changes AS c INDEXED BY idx_impact_changes_time
                WHERE changed_at>? AND (before_score IS NULL OR before_score<?) AND after_score>=?
                  AND (trade_time IS NULL OR NOT EXISTS (
                    SELECT 1 FROM news_impact_changes prior WHERE prior.news_id=c.news_id
                      AND prior.trade_time=c.trade_time AND prior.seq<c.seq AND prior.before_score<?
                      AND prior.after_score>=?))
                UNION ALL SELECT id,rumor_alert_at,'rumor_'||rumor_status,1,0 FROM news WHERE ? AND rumor_alert_at>?
                    AND rumor_status IN ('confirmed','denied') AND rumor_assessment_json IS NOT NULL
            ), events AS (
                SELECT *,row_number() OVER (PARTITION BY news_id ORDER BY resolution DESC,stamp DESC,seq DESC) AS rn
                FROM triggers
            ) SELECT news.*,events.stamp,events.reason AS alert_reason FROM events JOIN news ON news.id=events.news_id
              WHERE rn=1 AND coalesce(news.row_valid,1)=1 AND news.scored_at IS NOT NULL AND (resolution=1 OR news.impact_score>=?) {watch_filter} {page_filter}
              ORDER BY events.stamp,news.id LIMIT 21""",
                                (isoformat(since).rstrip("Z"), min_impact, min_impact, min_impact, min_impact, self.rumor_verdict_alerts, isoformat(since).rstrip("Z"),
                                 min_impact, *(after or ()))).fetchall()
        cursor = f"{rows[19]['stamp']}Z|{rows[19]['id']}" if len(rows) > 20 else None
        return [dict(row) for row in rows[:20]], cursor

    def get_news(self, news_id: str) -> dict[str, Any] | None:
        with self.db.news_snapshot() as conn:
            row = conn.execute("SELECT * FROM news WHERE id=? AND scored_at IS NOT NULL AND coalesce(row_valid,1)=1", (news_id,)).fetchone()
            return dict(row) if row else None

    def count_24h(self) -> int:
        cutoff = isoformat(utc_now() - timedelta(hours=24))
        with self.db.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM news WHERE scored_at IS NOT NULL AND published_at>=?", (cutoff,)).fetchone()[0])

    def _ref_instruments(self, ids: set[str]) -> dict[str, dict]:
        return self.db.get_instruments(ids) | {key: INDEX_BY_ID[key] for key in ids & INDEX_BY_ID.keys()}

    def serialize_many(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ids = {
            ref.get("instrument_id")
            for row in rows
            for ref in _json(row["instruments_json"], [])
            if ref.get("instrument_id")
        }
        instruments = self._ref_instruments(ids)
        cached_quotes = current_quotes(self.db, instruments)
        return [self.serialize(row, instruments, cached_quotes) for row in rows]

    def serialize(
        self, row: dict[str, Any], instruments: dict[str, dict[str, Any]] | None = None,
        cached_quotes: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        row_refs = _json(row["instruments_json"], [])
        ids = {ref.get("instrument_id") for ref in row_refs if ref.get("instrument_id")}
        if instruments is None:
            instruments = self._ref_instruments(ids)
        if cached_quotes is None:
            cached_quotes = current_quotes(self.db, instruments)
        refs = []
        for ref in row_refs:
            instrument = instruments.get(ref["instrument_id"])
            quote = cached_quotes.get(ref["instrument_id"])
            refs.append({
                **ref,
                "name_zh": instrument.get("name_zh") if instrument else None,
                "market": instrument.get("market") if instrument else None,
                "change_pct": quote.get("change_pct") if quote and not quote["stale"] else None,
            })
        primary = max(refs, key=lambda ref: ref.get("relevance") or 0, default=None)
        access = mainland_access(instruments.get(primary["instrument_id"])) if primary else None
        title = _chinese_title(row["title_zh"], row["title"], row["lang"])
        pending_title = f"传闻：{_PENDING_TITLE}" if row["is_rumor"] else _PENDING_TITLE
        title_original = row["title_original"] or (row["title"] if row["lang"] == "en" or not title else None)
        source_name = row["source_name"]
        community = is_community_source(row["source_type"], source_name)
        return {
            "id": row["id"], "title": title or pending_title, "title_original": title_original,
            "summary": "" if community else row["summary"] or "", "source_name": source_name,
            "source_display": (source_name if row["source_type"] in UNVERIFIED_RSS_TYPES else _source_display(source_name)),
            "source_type": "social" if community else row["source_type"],
            "source_url": row["source_url"],
            "related_sources": public_related_sources(row),
            "author": None if community else row["author"], "published_at": row["published_at"], "scored_at": row["scored_at"],
            "is_rumor": bool(row["is_rumor"]),
            "rumor_status": row["rumor_status"], "rumor_status_at": row["rumor_status_at"],
            "alert_reason": row["alert_reason"] if "alert_reason" in row.keys() else None,
            "verification_status": row["verification_status"], "credibility": row["credibility"],
            "impact_score": row["impact_score"], "signal": row["signal"], "reason": row["reason"],
            "analysis": row["analysis"], "event_type": row["event_type"], "lang": row["lang"],
            "model_version": row["model_version"], "score_breakdown": _json(row["score_breakdown_json"], None),
            "instruments": refs, "cn_access": access.model_dump() if access else None,
        }
