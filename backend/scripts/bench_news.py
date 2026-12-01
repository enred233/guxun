"""Time the impact feed on a disposable online backup (no listener or ingest jobs)."""

import argparse
import math
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--temp-dir", type=Path, help="directory for the disposable database")
    parser.add_argument("--as-of", help="replay the 24-hour feed at an ISO timestamp with offset")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "backend"), str(root / "scoring")]
    with TemporaryDirectory(dir=args.temp_dir, prefix="news-bench-") as folder:
        replica = Path(folder) / "bench.db"
        uri = args.db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(replica)) as dest:
            source.backup(dest)
        os.environ.update(DB_PATH=str(replica.resolve()), API_TOKEN="", SCORER="heuristic", FINNHUB_API_KEY="")
        start = perf_counter()
        from fastapi.testclient import TestClient
        from app import main as api, news_store, signal_stats
        from app.timeutil import parse_datetime

        if args.as_of:
            clock = parse_datetime(args.as_of)
            news_store.utc_now = lambda: clock
            signal_stats.utc_now = lambda: clock
        db = api.app.state.db
        path = "/v1/news?sort=impact&limit=20"
        with patch.object(api.BackendScheduler, "start"), patch.object(api, "configure_logging"), TestClient(api.app) as client:
            def request():
                response = client.get(path)
                response.raise_for_status()
                return len(response.json()["items"])

            first = perf_counter()
            items = request()
            end = perf_counter()
            if not items:
                parser.error("empty feed; use --as-of within the snapshot's scored publication window")
            durations = []
            for _ in range(50):
                tick = perf_counter()
                request()
                durations.append(1000 * (perf_counter() - tick))
            print(f"news={db.count('news')} items={items} startup+first_ms={1000*(end-start):.1f} "
                  f"first_ms={1000*(end-first):.1f} n=50 p50_ms={median(durations):.1f} "
                  f"p95_ms={sorted(durations)[math.ceil(.95*len(durations))-1]:.1f}")

            # Explain the actual statements and registered functions used by this checkout.
            connect = db.connect

            @contextmanager
            def traced():
                with connect() as conn:
                    statements = []
                    conn.set_trace_callback(statements.append)
                    yield conn
                    conn.set_trace_callback(None)
                    for statement in statements:
                        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                            plan = conn.execute("EXPLAIN QUERY PLAN " + statement)
                            print(" | ".join(row[3] for row in plan))

            with patch.object(db, "connect", traced):
                request()


if __name__ == "__main__":
    main()
