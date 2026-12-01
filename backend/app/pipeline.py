from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import timedelta
from time import perf_counter

from apscheduler.schedulers.background import BackgroundScheduler
from stocknews_scoring import InstrumentLite, QuoteMove, Scorer
from stocknews_scoring import openai_usage
from stocknews_scoring.scorer import chain_for, is_current_model_version

from .collectors import collect_news
from .config import Settings
from .db import Database
from .indices import INDEX_BY_ID
from .instruments import refresh_instruments_daily
from .markets import refresh_a_trade_calendar
from .news_store import NewsStore
from .quotes import QuoteService, fresh_trade, quote_calendar
from .timeutil import isoformat, parse_datetime, utc_now

logger = logging.getLogger(__name__)
_REACTION_BATCH_SIZE = 32
# Backward-compatible alias; new keys are scorer_{provider}_cooldown_until.
_KIMI_COOLDOWN_KEY = "scorer_kimi_cooldown_until"


class IngestionService:
    def __init__(self, db: Database, quotes: QuoteService, settings: Settings):
        self.db = db
        self.quotes = quotes
        self.settings = settings
        self.news = NewsStore(db, rumor_verdict_alerts=settings.rumor_verdict_alerts)
        self._collection_locks = {group: threading.Lock() for group in settings.enabled_ingest_intervals}
        initial = {}
        for provider in chain_for(settings.scorer):
            if provider in {"heuristic", ""}:
                continue
            remaining = self._provider_cooldown_remaining(provider)
            if remaining:
                initial[provider] = remaining
        initial = initial or None
        self._scorer = Scorer(
            llm=settings.scorer, cooldown_seconds=settings.scorer_cooldown_minutes * 60,
            initial_cooldowns=initial,
            on_quota_cooldown=self._save_quota_cooldown,
        )
        self._universe_lock = threading.Lock()
        self._universe_loaded = False

    @staticmethod
    def _cooldown_meta_key(provider: str) -> str:
        return f"scorer_{provider}_cooldown_until"

    def _provider_cooldown_remaining(self, provider: str) -> float:
        deadline = self.db.get_meta(self._cooldown_meta_key(provider))
        if not deadline:
            return 0
        try:
            return max(0, (parse_datetime(deadline) - utc_now()).total_seconds())
        except (ValueError, OverflowError):
            logger.warning("Ignoring invalid saved %s cooldown deadline", provider)
            return 0

    def _save_quota_cooldown(self, provider: str, seconds: float) -> None:
        if provider == "heuristic":
            return
        deadline = utc_now() + timedelta(seconds=seconds)
        try:
            self.db.set_meta(self._cooldown_meta_key(provider), isoformat(deadline) or "")
        except sqlite3.Error:
            logger.warning("Could not save %s cooldown deadline", provider)

    @property
    def active_scorer(self) -> str:
        return self._scorer.active_provider

    def scorer_status(self) -> tuple[str, int]:
        return self._scorer.provider_status()

    def _get_scorer(self) -> Scorer:
        with self._universe_lock:
            if not self._universe_loaded:
                self._load_universe()
        return self._scorer

    def refresh_universe(self) -> None:
        with self._universe_lock:
            self._load_universe()

    def _load_universe(self) -> None:
        universe = [
            InstrumentLite(
                id=item["id"], symbol=item["symbol"], market=item["market"], name_zh=item.get("name_zh"),
                name_en=item.get("name_en"), aliases=item.get("aliases", []),
            )
            for item in self.db.all_instruments()
        ]
        self._scorer.set_universe(universe)
        self._universe_loaded = True

    def collect(self, group: str = "all") -> dict[str, int]:
        groups = [name for name in self._collection_locks if group in {"all", name}]
        if not groups:
            return {"added": 0, "duplicates": 0, "skipped": 1}
        acquired = []
        added = duplicates = 0
        try:
            for name in groups:
                lock = self._collection_locks[name]
                if not lock.acquire(blocking=False):
                    return {"added": 0, "duplicates": 0, "skipped": 1}
                acquired.append(lock)
            collected, successes = collect_news(
                self.db.list_watchlist() if "regular" in groups else [], self.settings.finnhub_api_key,
                group=group, db=self.db, settings=self.settings,
            )
            added, duplicates = self.news.add_many(collected)
            if successes:
                self.db.set_meta("last_ingest_at", isoformat(utc_now()) or "")
            return {"added": added, "duplicates": duplicates, "skipped": 0}
        except Exception as exc:
            logger.exception("Ingestion pipeline failed: %s", exc)
            return {"added": added, "duplicates": duplicates, "skipped": 0}
        finally:
            for lock in acquired:
                lock.release()

    def process_scores(self) -> None:
        # Translation and scoring use the same LLM providers; isolate so one
        # unexpected failure cannot skip the rest of the round.
        try:
            self.translate_pending()
        except Exception:
            logger.exception("Headline translation failed")
        try:
            self.score_pending()
        except Exception:
            logger.exception("Scoring pending news failed")
        # A sustained influx can keep the new-score batch full. Give old scores
        # their own rate-limited slot after each attempt to score fresh news.
        try:
            self.rescore_stale()
        except Exception:
            logger.exception("Stale rescore failed")

    def translate_pending(self) -> int:
        if self.active_scorer == "heuristic":
            return 0
        batch = self.news.pending_translations()
        if not batch or not self.news.claim_translation_slot(self.settings.rescore_llm_interval_sec):
            return 0
        translations = self._scorer.translate_batch(
            [self.news.raw_from_row(row) for row in batch], {row["id"]: row["reason"] or "" for row in batch},
        )
        saved = self.news.apply_translations(batch, translations)
        logger.info("Headline translation batch: pending=%d translated=%d", len(batch), saved)
        return saved

    def score_pending(self) -> int:
        started = perf_counter()
        pending = self.news.unscored(24)
        scorer = self._get_scorer()
        recent_titles = self.news.recent_titles(6)
        scored = 0
        versions: set[str] = set()
        for start in range(0, len(pending), 12):
            batch = pending[start:start + 12]
            try:
                results = scorer.score_batch(batch, recent_titles=recent_titles)
                for item, result in zip(batch, results, strict=True):
                    if self.news.save_score(result, source_item=item, llm_pending=self._awaits_llm(result.model_version)):
                        recent_titles.append(result.title_zh)
                        versions.add(result.model_version)
                        scored += 1
            except Exception as exc:
                logger.exception("Scoring batch failed: %s", exc)
        logger.info(
            "Scoring round: pending=%d scored=%d elapsed_ms=%.1f versions=%s",
            len(pending), scored, (perf_counter() - started) * 1000, ",".join(sorted(versions)) or "none",
        )
        return scored

    def _awaits_llm(self, version: str) -> bool:
        return (self.settings.scorer != "heuristic" and self.active_scorer == "heuristic"
                and version.startswith("heuristic"))

    def rescore_stale(self, *, heuristic_only: bool = False) -> int:
        scorer = self._get_scorer()
        rules_only = heuristic_only or scorer.active_provider == "heuristic"
        total = 0
        while batch := self.news.stale(include_llm_pending=not rules_only):
            if not rules_only and not self.news.claim_llm_rescore_slot(self.settings.rescore_llm_interval_sec):
                break
            if not rules_only and scorer.active_provider == "openai":
                try:
                    openai_usage.ensure_rescore_budget()
                except openai_usage.BudgetExceeded as exc:
                    logger.warning("Skipping OpenAI backlog rescore: %s", exc)
                    break
            oldest = min(item.published_at for item in batch)
            history = self.news.recent_titles(before=oldest)
            if not rules_only and scorer.active_provider == "openai":
                with openai_usage.purpose("rescore"):
                    results = scorer.score_batch(batch, recent_titles=history, heuristic_only=rules_only)
            else:
                results = scorer.score_batch(batch, recent_titles=history, heuristic_only=rules_only)
            updated = sum(
                self.news.save_score(result, source_item=item, require_stale=True, include_llm_pending=not rules_only,
                                     llm_pending=not heuristic_only and self._awaits_llm(result.model_version))
                for item, result in zip(batch, results, strict=True)
            )
            total += updated
            rules_only = rules_only or scorer.active_provider == "heuristic"
            if not rules_only or not updated:
                break
        if total:
            logger.info("Rescored %d older news items (heuristic_only=%s)", total, rules_only)
        return total

    def refresh_quotes(self) -> None:
        rows = self.news.recent_scored(24)
        ids = self.news.recent_instrument_hints(24) | {
            ref["instrument_id"]
            for row in rows
            for ref in json.loads(row["instruments_json"] or "[]")
            if ref.get("instrument_id")
        }
        instruments = {row["instrument_id"]: row["instrument"] for row in self.db.list_watchlist()}
        instruments.update(self.db.get_instruments(ids - instruments.keys()))
        instruments.update(INDEX_BY_ID)
        receipts = self.quotes.refresh_quotes(list(instruments.values()))
        if receipts and rows:
            self._update_reactions(rows, instruments, receipts)

    def _update_reactions(self, rows: list[dict], instruments: dict[str, dict], receipts: dict[str, list[dict]]) -> None:
        # Keep the actual observations in memory. A cache row (even one which
        # just became the best display price) is never evidence for a reaction.
        a_days = quote_calendar(self.db, instruments.values(), utc_now())
        affected = [row for row in rows if is_current_model_version(row["model_version"])
                    and any(ref["instrument_id"] in receipts for ref in json.loads(row["instruments_json"]))]
        scorer = self._get_scorer()
        for start in range(0, len(affected), _REACTION_BATCH_SIZE):
            with self.db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for row in affected[start:start + _REACTION_BATCH_SIZE]:
                    conn.execute("SAVEPOINT reaction")
                    try:
                        self._apply_reaction(conn, row, instruments, receipts, scorer, a_days)
                    except Exception as exc:
                        conn.execute("ROLLBACK TO reaction")
                        logger.warning("Reaction update failed for %s: %s", row["id"], exc)
                    finally:
                        conn.execute("RELEASE reaction")

    def _apply_reaction(self, conn: sqlite3.Connection, row: dict, instruments: dict, receipts: dict,
                        scorer: Scorer, a_days: set[str] | None) -> None:
        stored = conn.execute("SELECT * FROM news WHERE id=? AND scored_at=? AND model_version=?",
                              (row["id"], row["scored_at"], row["model_version"])).fetchone()
        if stored is None:
            return
        now = utc_now()
        published = parse_datetime(stored["published_at"])
        result = self.news.score_from_row(stored)
        trades = json.loads(stored["reaction_trades_json"])
        moves = {}
        for ref in result.instruments:
            key = ref.instrument_id
            floor = max(published, parse_datetime(trades[key])) if key in trades else published
            for q in receipts.get(key, ()):
                traded = parse_datetime(q["as_of"])
                if traded > floor and q["change_pct"] is not None and fresh_trade(q, instruments[key]["market"], now, a_days):
                    moves[key] = QuoteMove(change_pct=q["change_pct"], volume_ratio=None)
                    trades[key] = isoformat(traded)
                    floor = traded
        if moves:
            updated, winner = scorer.reaction_with_instrument(result, moves)
            if winner is not None:
                conn.execute("UPDATE news SET reaction_trades_json=? WHERE id=?", (json.dumps(trades), result.news_id))
                if updated != result:
                    self.news.save_reaction(conn, updated, row["scored_at"], now, trades[winner])


class BackendScheduler:
    def __init__(self, db: Database, ingestion: IngestionService):
        self.db = db
        self.ingestion = ingestion
        self.scheduler = BackgroundScheduler(timezone="UTC")

    def start(self) -> None:
        settings = self.ingestion.settings
        intervals = settings.ingest_intervals
        for group, seconds in settings.enabled_ingest_intervals.items():
            self.scheduler.add_job(
                self.ingestion.collect, "interval", seconds=seconds, args=(group,),
                id=f"news-ingestion-{group}", max_instances=1, coalesce=True, next_run_time=utc_now(),
            )
        self.scheduler.add_job(
            self.ingestion.refresh_quotes, "interval", seconds=20,
            id="quote-refresh", max_instances=1, coalesce=True, next_run_time=utc_now(),
        )
        self.scheduler.add_job(
            self.ingestion.process_scores, "interval", seconds=min(intervals["fast"], intervals["regular"]),
            id="news-scoring", max_instances=1, coalesce=True, next_run_time=utc_now(),
        )
        self.scheduler.add_job(
            self._refresh_reference_data, "interval", hours=24,
            id="reference-data", max_instances=1, coalesce=True, next_run_time=utc_now() + timedelta(minutes=5),
        )
        self.scheduler.add_job(
            self.ingestion.news.purge, "interval", hours=24,
            id="news-retention", max_instances=1, coalesce=True, next_run_time=utc_now(),
        )
        self.scheduler.start()

    def _refresh_reference_data(self) -> None:
        try:
            refresh_instruments_daily(self.db)
            self.ingestion.refresh_universe()
        except Exception as exc:
            logger.warning("Daily instrument refresh failed: %s", exc)
        try:
            if self.db.begin_source_attempt("calendar:a-share:sina"):
                if refresh_a_trade_calendar(self.db):
                    self.db.record_source_success("calendar:a-share:sina")
                else:
                    self.db.release_source_probe("calendar:a-share:sina")
        except Exception as exc:
            self.db.record_source_error("calendar:a-share:sina", exc)
            logger.warning("A-share trade calendar refresh failed: %s", type(exc).__name__)

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
