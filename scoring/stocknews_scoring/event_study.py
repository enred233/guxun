"""Evaluate stored news scores from a read-only SQLite snapshot against daily closes."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sqlite3
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from math import sqrt
from pathlib import Path
from statistics import fmean, stdev
from typing import Protocol
from zoneinfo import ZoneInfo

from .backtest import DIRECTIONS, HORIZONS, _timestamp, _valid_close, run_backtest
from .daily_prices import BENCHMARKS, MARKET_ZONES, DailyPrices, SQLiteDailyPrices
from .heuristic import EntityMatcher
from .models import InstrumentLite, RawNews

MARKET_COST_PCT = {"A": 0.10, "HK": 0.20, "US": 0.05}
IMPACT_BUCKETS = ("0–<40", "40–<60", "60–<80", "80–100")
CLOSE_HOURS = {"A": 15, "HK": 16, "US": 16}
# Exchange cash-equity schedules for the fixed 2026 study. Keep scheduled
# sessions with unavailable prices in the calendar so a horizon never skips one.
HOLIDAYS_2026 = {
    "A": "01-01 01-02 02-16 02-17 02-18 02-19 02-20 02-23 04-06 05-01 05-04 05-05 "
         "06-19 09-25 10-01 10-02 10-05 10-06 10-07",
    "HK": "01-01 02-17 02-18 02-19 04-03 04-06 04-07 05-01 05-25 06-19 07-01 10-01 10-19 12-25",
    "US": "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
}
EARLY_CLOSES_2026 = {"A": {}, "HK": {"02-16": 12, "12-24": 12, "12-31": 12},
                     "US": {"11-27": 13, "12-24": 13}}


class ClosePrices(Protocol):
    def closes(self, key: str, market: str, start: date, end: date) -> tuple[dict[str, float | None], str | None]: ...


@dataclass(frozen=True)
class Event:
    news_id: str
    instrument_id: str
    market: str
    signal: str
    impact_score: float
    published_at: datetime
    score_ready_at: datetime


@dataclass(frozen=True)
class PlannedEvent:
    event: Event
    anchor: datetime
    entry: datetime
    exits: dict[int, datetime]


def _load_events(snapshot: Path, as_of: datetime, *, first_scores: bool, fixed_calendar: bool) -> tuple[list[Event], dict]:
    exclusions = Counter()
    model_versions = Counter()
    scored_publications = []
    score_timestamps = []
    events = []
    with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        market_by_id = {}
        universe = []
        for row in conn.execute("SELECT * FROM instruments WHERE tradable_for_mainland = 1"):
            market_by_id[row["id"]] = row["market"]
            universe.append(InstrumentLite(row["id"], row["symbol"], row["market"], row["name_zh"],
                                           row["name_en"], json.loads(row["aliases_json"] or "[]")))
        matcher = EntityMatcher(universe)
        history_available = first_scores and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_score_history'"
        ).fetchone() is not None
        query = """SELECT id, title, title_original, summary, source_name, published_at, created_at,
                   scored_at, reaction_at, signal, impact_score, model_version, instruments_json FROM news"""
        if history_available:
            query += """ n WHERE NOT EXISTS (SELECT 1 FROM news_score_history h WHERE h.news_id=n.id)
                UNION ALL
                SELECT h.news_id, h.title, h.title_original, h.summary, h.source_name, h.published_at,
                    NULL, h.scored_at, h.reaction_at, h.signal, h.impact_score, h.model_version, h.instruments_json
                FROM news_score_history h
                WHERE h.scored_at = (SELECT s.scored_at FROM news_score_history s WHERE s.news_id=h.news_id
                    ORDER BY julianday(s.scored_at), s.scored_at LIMIT 1)"""
        for row in conn.execute(query + " ORDER BY id"):
            if row["scored_at"] is None:
                exclusions["unscored"] += 1
                continue
            published = _timestamp(row["published_at"])
            score_ready = max(_timestamp(row[column]) for column in
                              ("published_at", "created_at", "scored_at", "reaction_at") if row[column])
            if score_ready > as_of:
                exclusions["stored_score_after_cutoff"] += 1
                continue
            scored_publications.append(published)
            score_timestamps.append(score_ready)
            model_versions[row["model_version"] or "unknown"] += 1
            impact = row["impact_score"]
            if row["signal"] not in DIRECTIONS or impact is None or not 0 <= impact <= 100:
                exclusions["invalid_score"] += 1
                continue
            refs = json.loads(row["instruments_json"] or "[]")
            if len(refs) != 1:
                exclusions["zero_or_multiple_stored_instruments"] += 1
                continue
            instrument_id = refs[0]["instrument_id"]
            market = market_by_id.get(instrument_id)
            if market not in BENCHMARKS:
                exclusions["instrument_outside_study_universe"] += 1
                continue
            raw = RawNews(row["id"], row["title_original"] or row["title"], row["summary"],
                          row["source_name"], published)
            direct = {ref.instrument_id for ref in matcher.associate(raw).mentioned}
            if direct != {instrument_id}:
                exclusions["not_one_clear_direct_instrument"] += 1
                continue
            if fixed_calendar and published.year != 2026:
                exclusions["outside_2026_calendar"] += 1
                continue
            events.append(Event(row["id"], instrument_id, market, row["signal"], impact, published, score_ready))
    return events, {
        "snapshot_news": len(events) + sum(exclusions.values()),
        "eligible_direct_events": len(events),
        "selection_exclusions": dict(exclusions),
        "stored_score_versions": dict(model_versions),
        "scored_publication_range_utc": _utc_range(scored_publications),
        "score_ready_range_utc": _utc_range(score_timestamps),
        "score_selection": "first_recorded_score" if history_available else "snapshot_score",
    }


def _utc_range(stamps: list[datetime]) -> list[str]:
    return [stamp.astimezone(timezone.utc).isoformat() for stamp in (min(stamps), max(stamps))] if stamps else []


def sessions_2026(market: str) -> list[datetime]:
    zone = ZoneInfo(MARKET_ZONES[market])
    start = date(2026, 1, 1)
    schedule = []
    holidays = set(HOLIDAYS_2026[market].split())
    for offset in range(365):
        day = start + timedelta(days=offset)
        key = day.strftime("%m-%d")
        if day.weekday() < 5 and key not in holidays:
            hour = EARLY_CLOSES_2026[market].get(key, CLOSE_HOURS[market])
            schedule.append(datetime.combine(day, time(hour), tzinfo=zone))
    return schedule


def _complete(close: datetime, market: str, as_of: datetime) -> bool:
    # HK eligibility ends at the start of the closing auction (and on certain
    # days the morning auction), but its prices are not final until the auction ends.
    lag = timedelta(minutes=10) if market == "HK" else timedelta()
    return close + lag <= as_of


def _plan(events: list[Event], calendars: dict[str, list[datetime]],
          align_on_score: bool) -> tuple[list[PlannedEvent], dict]:
    counts = Counter()
    planned = []
    occupied = set()
    for event in sorted(events, key=lambda item: (
        item.score_ready_at if align_on_score else item.published_at, item.score_ready_at, item.news_id,
    )):
        sessions = calendars[event.market]
        anchor = event.score_ready_at if align_on_score else event.published_at
        index = bisect_right(sessions, anchor)
        if index == len(sessions):
            counts["outside_calendar_end"] += 1
            continue
        entry = sessions[index]
        if not align_on_score and event.score_ready_at >= entry:
            counts["score_unavailable_before_publication_entry"] += 1
            continue
        key = (event.instrument_id, entry.date())
        if key in occupied:
            counts["same_instrument_entry_day"] += 1
            continue
        occupied.add(key)
        exits = {h: sessions[index + h] for h in HORIZONS if index + h < len(sessions)}
        planned.append(PlannedEvent(event, anchor, entry, exits))
    return planned, dict(counts)


def _measure_plan(planned: list[PlannedEvent], benchmark_by_market: dict[str, str], calendars: dict[str, list[datetime]],
                  prices: dict[str, dict], as_of: datetime) -> list[dict]:
    benchmark_closes = {
        benchmark: {stamp.isoformat(): prices[benchmark].get(stamp.date().isoformat())
                    for stamp in calendars[market] if _complete(stamp, market, as_of)}
        for market, benchmark in benchmark_by_market.items()
    }
    report = run_backtest({
        "benchmark_closes": benchmark_closes,
        "instrument_closes": prices,
        "instrument_benchmarks": {item.event.instrument_id: benchmark_by_market[item.event.market] for item in planned},
        "events": [{"instrument_id": item.event.instrument_id, "published_at": item.anchor.isoformat(),
                    "signal": item.event.signal} for item in planned],
    })
    results = report["results"]
    for result, item in zip(results, planned, strict=True):
        event = item.event
        result.update({"news_id": event.news_id, "market": event.market, "impact_score": event.impact_score,
                       "published_at": event.published_at.isoformat(), "score_ready_at": event.score_ready_at.isoformat(),
                       "planned_entry_date": item.entry.date().isoformat()})
        for horizon in HORIZONS:
            row = result["horizons"][str(horizon)]
            exit_at = item.exits.get(horizon)
            if exit_at is None:
                row["excluded"] = "outside_calendar_end"
            elif not _complete(exit_at, event.market, as_of):
                row["excluded"] = "exit_after_cutoff"
            if exit_at is not None:
                row["planned_exit_date"] = exit_at.date().isoformat()
            if "excluded" not in row and (direction := DIRECTIONS[event.signal]):
                row["net_directional_return_pct"] = direction * row["excess_return_pct"] - MARKET_COST_PCT[event.market]
    return results


def _mean_and_t(values: list[float]) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    mean = fmean(values)
    sample_stddev = stdev(values) if len(values) >= 2 else 0
    t_stat = mean / (sample_stddev / sqrt(len(values))) if sample_stddev > 0 else None
    return mean, t_stat


def _stats(events: list[dict]) -> dict:
    stats = {}
    for horizon in HORIZONS:
        rows = [event["horizons"][str(horizon)] for event in events]
        measured = [row for row in rows if "excluded" not in row]
        gross = [row["excess_return_pct"] for row in measured]
        hits = [row["hit"] for row in measured if row["hit"] is not None]
        net = [row["net_directional_return_pct"] for row in measured if "net_directional_return_pct" in row]
        mean, t_stat = _mean_and_t(gross)
        net_mean, net_t_stat = _mean_and_t(net)
        stats[str(horizon)] = {
            "observations": len(measured), "directional_observations": len(hits),
            "mean_excess_return_pct": mean, "t_stat": t_stat, "directional_hit_rate": fmean(hits) if hits else None,
            "mean_net_directional_return_pct": net_mean, "net_t_stat": net_t_stat,
            "net_hit_rate": fmean(value > 0 for value in net) if net else None,
            "exclusions": dict(Counter(row["excluded"] for row in rows if "excluded" in row)),
        }
    return {"events": len(events), "horizons": stats}


def _bucket(score: float) -> str:
    return IMPACT_BUCKETS[sum(score >= limit for limit in (40, 60, 80))]


def _breakdown(rows: list[dict]) -> dict:
    return {
        "total": _stats(rows),
        "signals": {signal: _stats([row for row in rows if row["signal"] == signal]) for signal in DIRECTIONS},
        "impact_buckets": {bucket: _stats([row for row in rows if _bucket(row["impact_score"]) == bucket])
                           for bucket in IMPACT_BUCKETS},
    }


def evaluate_snapshot(
    snapshot: Path, as_of: datetime, prices: ClosePrices | None = None, *,
    calendars: dict[str, list[datetime]] | None = None, first_scores: bool = False,
) -> dict:
    fixed_calendar = calendars is None
    if as_of.utcoffset() is None or (fixed_calendar and as_of.year != 2026):
        raise ValueError("--as-of needs an explicit timezone and a date in the study calendar")
    use_stored_prices = prices is None
    prices = prices if prices is not None else SQLiteDailyPrices(snapshot)
    events, audit = _load_events(snapshot, as_of, first_scores=first_scores, fixed_calendar=fixed_calendar)
    if calendars is None:
        calendars = {market: sessions_2026(market) for market in BENCHMARKS}
    plans = {timing: _plan(events, calendars, use_score) for timing, use_score in
             (("publication", False), ("score_ready", True))}
    markets = {**{benchmark: market for market, benchmark in BENCHMARKS.items()}, "QQQ": "US"}
    for planned, _ in plans.values():
        for item in planned:
            event = item.event
            if any(_complete(exit_at, event.market, as_of) for exit_at in item.exits.values()):
                markets[event.instrument_id] = event.market

    # Download only prices for outcomes that could have matured, plus the four benchmarks.
    first_event = min((event.published_at for event in events), default=as_of)

    def fetch(item: tuple[str, str]) -> tuple[str, dict, dict]:
        key, market = item
        zone = ZoneInfo(MARKET_ZONES[market])
        first_day = first_event.astimezone(zone).date() - timedelta(days=14)
        completed = [close.date() for close in calendars[market] if _complete(close, market, as_of)]
        end = completed[-1] + timedelta(days=1) if completed else first_day
        closes, source = prices.closes(key, market, first_day, end)
        valid_days = [day for day, price in closes.items() if _valid_close(price)]
        coverage = {"market": market, "source": source, "valid_closes": len(valid_days),
                    "first_valid_date": min(valid_days, default=None), "last_valid_date": max(valid_days, default=None),
                    "last_completed_session": str(completed[-1]) if completed else None}
        return key, closes, coverage

    with ThreadPoolExecutor(max_workers=4) as pool:
        market_data = list(pool.map(fetch, sorted(markets.items())))
    closes = {key: bars for key, bars, _ in market_data}
    report = {}
    for timing, (planned, exclusions) in plans.items():
        result = _measure_plan(planned, BENCHMARKS, calendars, closes, as_of)
        us_only = [item for item in planned if item.event.market == "US"]
        qqq = _measure_plan(us_only, {"US": "QQQ"}, calendars, closes, as_of)
        report[timing] = {
            "planning_exclusions": exclusions, **_breakdown(result),
            "markets": {market: _breakdown([row for row in result if row["market"] == market])
                        for market in BENCHMARKS},
            "us_qqq_sensitivity": _breakdown(qqq), "results": result, "us_qqq_results": qqq,
        }
    with snapshot.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "as_of": as_of.astimezone(timezone.utc).isoformat(),
        "snapshot_sha256": digest,
        "price_basis": "provider_closing_prices" if use_stored_prices else "supplied_daily_closes",
        **audit, "price_coverage": {key: coverage for key, _, coverage in market_data}, **report,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="SQLite online backup file")
    parser.add_argument("--as-of", type=_timestamp, required=True, help="2026 price cutoff with UTC offset")
    parser.add_argument("--cache", type=Path, default=Path(__file__).resolve().parents[1] / ".cache" / "event-study-r3")
    parser.add_argument("--sqlite-closes", action="store_true", help="Use stored closes and the first recorded scores")
    parser.add_argument("--out", type=Path, help="JSON report path, defaults to stdout")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        if args.out is not None and args.out.resolve() == args.snapshot.resolve():
            parser.error("--out must be a different file from the SQLite snapshot")
        if args.as_of > datetime.now(timezone.utc):
            raise ValueError("--as-of cannot use future prices")
        prices = None if args.sqlite_closes else DailyPrices(args.cache)
        report = evaluate_snapshot(args.snapshot, args.as_of, prices, first_scores=args.sqlite_closes)
        output = json.dumps(report, ensure_ascii=args.out is None, indent=2, allow_nan=False) + "\n"
        if args.out is None:
            print(output, end="")
        else:
            args.out.write_text(output, encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
