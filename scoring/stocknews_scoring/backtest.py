"""Offline T+1 and T+3 event study using synchronized daily closes."""

from __future__ import annotations

import argparse
import json
import math
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean

HORIZONS = (1, 3)
DIRECTIONS = {"利好": 1, "利空": -1, "观望": 0}


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError(f"timestamp needs a UTC offset: {value}")
    return parsed


def _valid_close(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _calendar(closes: dict) -> tuple[list[datetime], list[str], dict]:
    sessions = []
    prices = {}
    for stamp, close in closes.items():
        local_close = _timestamp(stamp)
        day = local_close.date().isoformat()
        if day in prices:
            raise ValueError(f"multiple benchmark closes for {day}")
        prices[day] = close
        sessions.append((local_close.astimezone(timezone.utc), day))
    sessions.sort()
    return [time for time, _ in sessions], [day for _, day in sessions], prices


def _measure(entry: str, exit_day: str, stock: dict, benchmark: dict, direction: int) -> dict:
    start, end = stock.get(entry), stock.get(exit_day)
    if not (_valid_close(start) and _valid_close(end)):
        return {"exit_date": exit_day, "excluded": "missing_instrument_close"}
    benchmark_start, benchmark_end = benchmark[entry], benchmark[exit_day]
    if not (_valid_close(benchmark_start) and _valid_close(benchmark_end)):
        return {"exit_date": exit_day, "excluded": "missing_benchmark_close"}
    excess = 100 * (end / start - benchmark_end / benchmark_start)
    if not math.isfinite(excess):
        return {"exit_date": exit_day, "excluded": "invalid_return"}
    return {
        "exit_date": exit_day,
        "excess_return_pct": excess,
        "hit": excess * direction > 0 if direction else None,
    }


def _summarize(rows: list[dict]) -> dict:
    observations = [row for row in rows if "excluded" not in row]
    directional = [row["hit"] for row in observations if row["hit"] is not None]
    hits = sum(directional)
    return {
        "observations": len(observations),
        "mean_excess_return_pct": fmean(row["excess_return_pct"] for row in observations)
        if observations else None,
        "directional_observations": len(directional),
        "hits": hits,
        "hit_rate": hits / len(directional) if directional else None,
        "excluded": dict(Counter(row["excluded"] for row in rows if "excluded" in row)),
    }


def run_backtest(dataset: dict) -> dict:
    """Evaluate JSON-shaped input. See examples/backtest.json for its schema.

    Include all regular benchmark sessions, using null for unavailable closes.
    Each market calendar must cover at least one close at or before the event.
    """
    calendars = {key: _calendar(closes) for key, closes in dataset["benchmark_closes"].items()}
    instrument_closes = dataset["instrument_closes"]
    instrument_benchmarks = dataset["instrument_benchmarks"]
    results = []
    for event in dataset["events"]:
        instrument_id = event["instrument_id"]
        signal = event["signal"]
        direction = DIRECTIONS[signal]
        published = _timestamp(event["published_at"]).astimezone(timezone.utc)
        benchmark_id = instrument_benchmarks.get(instrument_id)
        times, days, benchmark = calendars.get(benchmark_id, ([], [], {}))
        entry_index = bisect_right(times, published)

        exclusion = None
        entry = None
        if not times:
            exclusion = "missing_benchmark_calendar"
        elif entry_index == 0:
            exclusion = "publication_before_calendar"
        elif entry_index == len(times):
            exclusion = "no_entry_session"
        else:
            entry = days[entry_index]

        horizons = {}
        for horizon in HORIZONS:
            exit_index = entry_index + horizon
            if exclusion:
                row = {"excluded": exclusion}
            elif exit_index >= len(days):
                row = {"excluded": "no_exit_session"}
            else:
                row = _measure(entry, days[exit_index], instrument_closes.get(instrument_id, {}),
                               benchmark, direction)
            horizons[str(horizon)] = row
        results.append({
            "published_at": event["published_at"],
            "instrument_id": instrument_id,
            "benchmark_id": benchmark_id,
            "signal": signal,
            "entry_date": entry,
            "horizons": horizons,
        })

    return {
        "event_count": len(results),
        "horizons": {str(h): _summarize([row["horizons"][str(h)] for row in results]) for h in HORIZONS},
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON data in the format of examples/backtest.json")
    parser.add_argument("--out", type=Path, help="optional output file, defaults to stdout")
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        output = json.dumps(run_backtest(data), ensure_ascii=args.out is None, indent=2, allow_nan=False)
        if args.out:
            args.out.write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
