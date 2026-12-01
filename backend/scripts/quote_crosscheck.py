"""Compare uncached Tencent and Sina quotes for the watchlist in a SQLite snapshot."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scoring")]

from app.markets import market_status
from app.quotes import fetch_sina_batch, fetch_tencent_batch, quote_batches, supports_sina
from app.timeutil import isoformat, parse_datetime, utc_now


def read_watchlist(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("""
            SELECT i.* FROM watchlist w JOIN instruments i ON i.id=w.instrument_id
            ORDER BY w.added_at, i.id
        """)]


def read_feed(client, fetch, instruments):
    result = {}
    for batch in quote_batches(instruments):
        try:
            result.update(fetch(client, batch))
        except httpx.HTTPError as exc:
            # Only the exception type is needed. URLs and request headers may be private.
            print(f"WARN {fetch.__name__} {type(exc).__name__} batch_size={len(batch)}")
    return result


def report(instruments, tencent, sina, now):
    compared = alerts = unavailable = skipped = 0
    for item in instruments:
        key = item["id"]
        if not supports_sina(item):
            skipped += 1
            print(f"SKIP {key} Sina coverage")
            continue
        prices = []
        missing = []
        for name, rows in (("Tencent", tencent), ("Sina", sina)):
            row = rows.get(key)
            if not row or not row.get("last") or row["last"] <= 0 or row["stale"]:
                missing.append(name)
            else:
                prices.append(Decimal(str(row["last"])))
        if missing:
            unavailable += 1
            print(f"WARN {key} unavailable={','.join(missing)}")
            continue
        compared += 1
        tq, sq = prices
        diff = abs(tq - sq) * 100 / tq
        time_gap = abs((parse_datetime(tencent[key]["as_of"]) - parse_datetime(sina[key]["as_of"])).total_seconds())
        status = market_status(item["market"], now)[0]
        alert = diff > Decimal("0.5") or (status == "open" and time_gap > 120)
        alerts += int(alert)
        print(f"{'WARN' if alert else 'OK'} {key} Tencent={tq} Sina={sq} "
              f"diff={diff:.4f}% time_gap={time_gap:.0f}s market={status}")
    print(f"as_of={isoformat(now)} watchlist={len(instruments)} compared={compared} "
          f"alerts={alerts} unavailable={unavailable} skipped={skipped}")
    return int(bool(alerts or unavailable or not compared))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="read-only watchlist database")
    args = parser.parse_args()
    instruments = read_watchlist(args.db)
    covered = [item for item in instruments if supports_sina(item)]
    with (httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=True) as client,
          ThreadPoolExecutor(max_workers=2) as pool):
        tencent = pool.submit(read_feed, client, fetch_tencent_batch, covered)
        sina = pool.submit(read_feed, client, fetch_sina_batch, covered)
        return report(instruments, tencent.result(), sina.result(), utc_now())


if __name__ == "__main__":
    raise SystemExit(main())
