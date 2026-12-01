"""Run an offline event study using the application's stored scores and closes."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zoneinfo import ZoneInfo

from stocknews_scoring.daily_prices import MARKET_ZONES
from stocknews_scoring.event_study import evaluate_snapshot

from .config import BACKEND_DIR, get_settings
from .daily_closes import cached_a_trade_dates, market_sessions
from .timeutil import parse_datetime, utc_now


def run_study(database: Path, as_of: datetime) -> dict:
    """Use one consistent, point-in-time SQLite copy, including committed WAL writes."""
    uri = database.resolve().as_uri() + "?mode=ro"
    with TemporaryDirectory(prefix="stocknews-study-") as directory:
        snapshot = Path(directory) / "study.db"
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
            earliest = target.execute("SELECT MIN(published_at) FROM news").fetchone()[0]
            has_history = target.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_score_history'"
            ).fetchone()
            if has_history:
                historic = target.execute("SELECT MIN(published_at) FROM news_score_history").fetchone()[0]
                if historic and (not earliest or historic < earliest):
                    earliest = historic
            a_trade_dates = cached_a_trade_dates(target)
        first = min(parse_datetime(earliest), as_of) if earliest else as_of
        calendars = {}
        for market, zone_name in MARKET_ZONES.items():
            zone = ZoneInfo(zone_name)
            start = first.astimezone(zone).date() - timedelta(days=14)
            cutoff = as_of.astimezone(zone).date()
            end = cutoff + timedelta(days=14)
            try:
                calendars[market] = market_sessions(market, start, end, a_trade_dates=a_trade_dates)
            except ValueError:
                if cutoff.year == end.year:
                    raise
                end = cutoff.replace(month=12, day=31)
                calendars[market] = market_sessions(market, start, end, a_trade_dates=a_trade_dates)
        return evaluate_snapshot(snapshot, as_of, calendars=calendars, first_scores=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="SQLite database or online-backup copy")
    parser.add_argument("--as-of", type=datetime.fromisoformat, help="Cutoff with UTC offset (default: now)")
    parser.add_argument("--out", type=Path, default=BACKEND_DIR / "data" / "event-study.json")
    args = parser.parse_args()
    try:
        database = (args.db or get_settings().db_path).resolve()
        output = args.out.resolve()
        if output == database or output in [database.with_name(database.name + suffix) for suffix in
                                             ("-wal", "-shm", "-journal")]:
            raise ValueError("--out must be separate from the SQLite database and its sidecars")
        now = utc_now()
        as_of = args.as_of or now
        if as_of.utcoffset() is None or as_of > now:
            raise ValueError("--as-of must have an explicit UTC offset and must not be in the future")
        report = run_study(database, as_of)
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
        try:
            temporary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                      encoding="utf-8")
            temporary_path.replace(output)
        finally:
            temporary_path.unlink(missing_ok=True)
        print(f"Event study written to {output}")
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
