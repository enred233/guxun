from datetime import timedelta

import httpx
import pytest

from app.timeutil import isoformat, parse_datetime
from scripts.quote_crosscheck import read_feed, read_watchlist, report


@pytest.mark.parametrize(("now", "price", "seconds", "exit_code"), [
    ("2026-11-25T02:00:00Z", 100.50, 120, 0),
    ("2026-11-25T02:00:00Z", 99.49, 120, 1),
    ("2026-11-25T02:00:00Z", 100.00, 121, 1),
    ("2026-11-25T04:00:00Z", 100.00, 121, 0),  # Lunch break.
    ("2026-11-25T09:00:00Z", 100.51, 121, 1),  # Price check also applies after close.
])
def test_report_thresholds_and_sessions(now, price, seconds, exit_code, capsys):
    item = {"id": "600519.SH", "market": "A"}
    moment = parse_datetime(now)
    tencent = {item["id"]: {"last": 100, "as_of": now, "stale": False}}
    sina = {item["id"]: {"last": price, "as_of": isoformat(moment - timedelta(seconds=seconds)), "stale": False}}
    assert report([item], tencent, sina, moment) == exit_code
    assert capsys.readouterr().out.startswith("WARN " if exit_code else "OK ")


def test_report_distinguishes_unavailable_quotes_from_uncovered_markets(db, capsys):
    items = read_watchlist(db.path)
    assert {item["id"] for item in items} == {row["instrument_id"] for row in db.list_watchlist()}
    assert report(items, {}, {}, parse_datetime("2026-11-25T02:00:00Z")) == 1
    out = capsys.readouterr().out
    assert "WARN 600519.SH unavailable=Tencent,Sina" in out
    assert "SKIP NVDA.US" in out
    assert "compared=0" in out


def test_read_feed_sanitizes_a_failed_batch_and_continues(capsys):
    items = [{"id": str(i)} for i in range(81)]

    def fetch(client, batch):
        if len(batch) == 80:
            raise httpx.ConnectError("private request details")
        return {batch[0]["id"]: {"last": 100}}

    with httpx.Client() as client:
        assert read_feed(client, fetch, items) == {"80": {"last": 100}}
    assert "private request details" not in capsys.readouterr().out
