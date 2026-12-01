import json
import logging
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from stocknews_scoring.daily_prices import MARKET_ZONES

from .daily_closes import cached_a_trade_dates, market_sessions
from .db import Database
from .migration_rows import instrument_refs
from .timeutil import parse_datetime, utc_now


@dataclass
class _Summary:
    samples: int = 0
    hits: int = 0
    pct_sum: float = 0

    def add(self, outcome: "_Outcome") -> None:
        self.samples += 1
        self.hits += outcome.hit
        self.pct_sum += outcome.pct

    def result(self) -> dict:
        return {"samples": self.samples, "hit_rate": self.hits / self.samples if self.samples >= 20 else None,
                "avg_next_day_pct": self.pct_sum / self.samples if self.samples else None}


# Apply eligibility after freezing the first known score across every representative of the event.
_FIRST_SIGNALS = """
    WITH ranked AS (
        SELECT h.news_id,h.published_at,h.scored_at,h.reaction_at,h.instruments_json,h.signal,h.impact_score,h.event_type,
               ROW_NUMBER() OVER (
                   PARTITION BY COALESCE(a.event_id,h.news_id)
                   ORDER BY rtrim(h.scored_at,'Z'),h.news_id
               ) AS position
        FROM news_score_history h LEFT JOIN news_event_aliases a ON a.news_id=h.news_id
        WHERE a.news_id IS NULL OR a.event_id IS NOT NULL
    )
    SELECT * FROM ranked WHERE position=1 AND impact_score>=? AND signal IN ('利好','利空')
"""


@dataclass(frozen=True)
class _Outcome:
    published: datetime
    completed: datetime
    market: str
    signal: str
    event_type: str | None
    pct: float

    @property
    def hit(self) -> bool:
        return self.pct > 0 if self.signal == "利好" else self.pct < 0


def _outcomes(db: Database, min_impact: float, now: datetime) -> Iterator[_Outcome]:
    with db.connect() as conn:
        conn.execute("BEGIN")
        has_prices = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_closes'").fetchone()
        if not has_prices:
            return
        a_dates = cached_a_trade_dates(conn)

        signals = []
        for row in conn.execute(_FIRST_SIGNALS, (min_impact,)):
            try:
                refs = instrument_refs(row["instruments_json"])
                published = parse_datetime(row["published_at"])
                ready = parse_datetime(row["scored_at"])
                if row["reaction_at"]:
                    ready = max(ready, parse_datetime(row["reaction_at"]))
            except (TypeError, ValueError, AttributeError, OverflowError, RecursionError) as exc:
                logging.getLogger(__name__).warning("Skipping score history for %s (%s)", row["news_id"], type(exc).__name__)
                continue
            primary = max(refs, key=lambda ref: ref["relevance"], default={}).get("instrument_id")
            if primary:
                signals.append((primary, row, published, ready))
        instruments = sorted({signal[0] for signal in signals})
        markets = dict(conn.execute("""SELECT value,(SELECT market FROM daily_closes
            WHERE instrument_id=ids.value LIMIT 1) FROM json_each(?) AS ids""", (json.dumps(instruments),)))

        @lru_cache(maxsize=32)
        def sessions(market, year):
            try:
                return market_sessions(market, date(year, 1, 1), date(year, 12, 31), a_trade_dates=a_dates)
            except ValueError:
                return []  # No verified exchange calendar for this year.

        observations = []
        needed = set()
        for primary, row, published, ready in signals:
            market = markets.get(primary)
            if market not in MARKET_ZONES:
                continue
            zone = ZoneInfo(MARKET_ZONES[market])
            local_year = published.astimezone(zone).year
            calendar = sessions(market, local_year)
            if not calendar:
                continue
            index = bisect_right(calendar, published)
            pair = calendar[index:index + 2]
            if len(pair) < 2 and local_year < now.astimezone(zone).year:
                pair += sessions(market, local_year + 1)[:2 - len(pair)]
            if len(pair) != 2:
                continue
            entry, exit_close = pair
            completed = exit_close + (timedelta(minutes=10) if market == "HK" else timedelta())
            if ready >= entry or completed > now:
                continue
            entry_key = primary, entry.date().isoformat()
            exit_key = primary, exit_close.date().isoformat()
            needed.update((entry_key, exit_key))
            observations.append((entry_key, exit_key, published, completed, market, row))
        prices = {(r[0], r[1]): r[2] for r in conn.execute("""SELECT d.instrument_id,d.trade_date,d.close
            FROM json_each(?) AS pairs JOIN daily_closes d ON d.instrument_id=json_extract(pairs.value,'$[0]')
            AND d.trade_date=json_extract(pairs.value,'$[1]')""", (json.dumps(sorted(needed)),))}
        for entry_key, exit_key, published, completed, market, row in observations:
            start, end = prices.get(entry_key), prices.get(exit_key)
            if start is not None and end is not None:
                yield _Outcome(published, completed, market, row["signal"], row["event_type"], (end / start - 1) * 100)


def signal_stats(db: Database, min_impact: float, now: datetime | None = None) -> dict:
    now = now or utc_now()
    overall, recent = _Summary(), _Summary()
    markets = {market: _Summary() for market in MARKET_ZONES}
    for outcome in _outcomes(db, min_impact, now):
        overall.add(outcome)
        markets[outcome.market].add(outcome)
        if outcome.published >= now - timedelta(days=30):
            recent.add(outcome)
    return {"overall": overall.result(), "last_30d": recent.result(),
            "by_market": {market: summary.result() for market, summary in markets.items()}}


class TrackRecords:
    """Batch lookups against completed observations strictly prior to each displayed article."""

    def __init__(self, db: Database):
        self.db = db
        self.lock = Lock()
        self.expires: float | None = None
        self.groups: dict[tuple, list[tuple[datetime, int]]] = {}

    def _refresh(self) -> None:
        groups = defaultdict(list)
        for outcome in sorted(_outcomes(self.db, 70, utc_now()), key=lambda obs: obs.completed):
            if outcome.event_type:
                series = groups[outcome.market, outcome.signal, outcome.event_type]
                hits = series[-1][1] if series else 0
                series.append((outcome.completed, hits + outcome.hit))
        self.groups = groups
        self.expires = monotonic() + 60

    def attach(self, items: list[dict]) -> list[dict]:
        groups = None
        for item in items:
            primary = max(item["instruments"], key=lambda ref: ref.get("relevance") or 0, default={})
            if not primary.get("market") or not item["event_type"] or item["signal"] == "观望":
                continue
            if groups is None:
                with self.lock:
                    if self.expires is None or monotonic() >= self.expires:
                        self._refresh()
                    groups = self.groups
            series = groups.get((primary["market"], item["signal"], item["event_type"]), [])
            samples = bisect_left(series, (parse_datetime(item["published_at"]),))
            if samples >= 20:
                item["track_record"] = {"samples": samples, "hit_rate": series[samples - 1][1] / samples}
        return items
