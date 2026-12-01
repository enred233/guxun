from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Event
from time import monotonic, sleep

import httpx
import pytest

from app import sparklines
from app.history import HistoryService
from app.markets import latest_opened_session
from app.quotes import QuoteService
from app.timeutil import isoformat, parse_datetime, utc_now


def chart(db, key, start, prices, prev_close=99):
    at = parse_datetime(start)
    points = [{"t": isoformat(at + timedelta(minutes=i)), "p": p} for i, p in enumerate(prices)]
    db.cache_history(key + ":1d", {"instrument_id": key, "range": "1d", "points": points, "prev_close": prev_close,
                                   "currency": "USD" if key.endswith(".US") else "CNY"})
    return points


def test_cross_market_batch_reuses_history_and_caches_failures_for_60s(client, db, monkeypatch):
    monkeypatch.setattr(sparklines, "utc_now", lambda: parse_datetime("2026-11-25T07:00:00Z"))
    clock = [10.0]
    monkeypatch.setattr(sparklines, "monotonic", lambda: clock[0])
    chart(db, "600519.SH", "2026-11-25T01:30:00Z", [100, 102])
    us = chart(db, "NVDA.US", "2026-11-24T14:30:00Z", range(100, 180))
    calls = []

    def unavailable(self, instrument, range_name, **kwargs):
        calls.append(instrument["id"])
        raise ValueError("provider unavailable")

    monkeypatch.setattr(HistoryService, "_tencent", unavailable)
    monkeypatch.setattr(HistoryService, "_yahoo", unavailable)
    ids = ["600519.SH", "NVDA.US", "00700.HK", "UNKNOWN"]

    def request(values):
        response = client.get("/v1/quotes/sparklines", params={"ids": ",".join(values)})
        assert response.status_code == 200
        return response.json()["items"]

    items = request(["600519.sh", *ids])
    assert [item["instrument_id"] for item in items] == ids
    assert items[0] == {"instrument_id": ids[0], "points": [100, 102], "prev_close": 99, "as_of": "2026-11-25T01:31:00Z"}
    assert len(items[1]["points"]) == 60
    assert items[1]["points"] == sorted(set(items[1]["points"]))
    assert (items[1]["points"][0], items[1]["points"][-1], items[1]["as_of"]) == (100, 179, us[-1]["t"])
    assert items[2:] == [{"instrument_id": i, "points": [], "prev_close": None, "as_of": None} for i in ids[2:]]
    assert calls and set(calls) == {"00700.HK"}
    chart(db, "00700.HK", "2026-11-25T01:30:00Z", [450], None)
    clock[0] += 59
    assert request(reversed(ids)) == list(reversed(items))
    clock[0] += 1
    assert request(ids)[2]["points"] == [450]


def test_batch_size_bounds(client):
    def status(ids):
        return client.get("/v1/quotes/sparklines", params={"ids": ids}).status_code
    assert status(" , ") == 400
    assert status(",".join(f"UNKNOWN{i}" for i in range(30))) == 200
    assert status(",".join(f"UNKNOWN{i}" for i in range(31))) == 400


def test_overlapping_requests_share_one_inflight_batch(db, monkeypatch):
    entered, release = Event(), Event()
    hits = []

    def session(self, instrument, day):
        hits.append(instrument["id"])
        entered.set()
        assert release.wait(timeout=5)
        return [{"t": "2026-11-25T14:30:00Z", "p": 1}], None

    monkeypatch.setattr(HistoryService, "get_session_history", session)
    with httpx.Client() as http:
        service = sparklines.SparklineService(HistoryService(db, QuoteService(db, http)))
        try:
            with ThreadPoolExecutor(max_workers=2) as clients:
                first = clients.submit(service.get, ["NVDA.US"])
                assert entered.wait(timeout=5)
                second = clients.submit(service.get, ["NVDA.US"])
                release.set()
                assert first.result() == second.result()
                assert first.result()["items"][0]["points"] == [1]
        finally:
            service.close()
    assert hits == ["NVDA.US"]


def test_cold_batch_returns_fast_symbol_before_deadline_and_reuses_slow_job(client, db, monkeypatch):
    monkeypatch.setattr(sparklines, "utc_now", lambda: parse_datetime("2026-11-25T16:00:00Z"))
    calls = []

    def session(self, instrument, day):
        calls.append(instrument["id"])
        sleep(8.5 if instrument["id"] == "NVDA.US" else 0.02)
        return [{"t": "2026-11-25T14:30:00Z", "p": 110}], 100

    monkeypatch.setattr(HistoryService, "get_session_history", session)
    start = monotonic()
    response = client.get("/v1/quotes/sparklines", params={"ids": "NVDA.US,AAPL.US"})
    elapsed = monotonic() - start
    assert elapsed < 6.5
    slow, fast = response.json()["items"]
    assert (slow["instrument_id"], slow["points"]) == ("NVDA.US", [])
    assert (fast["instrument_id"], fast["points"]) == ("AAPL.US", [110])
    monkeypatch.setattr(sparklines, "BATCH_TIMEOUT", 0.05)
    for cached_at, expected in [("2026-11-24T14:30:00Z", []), ("2026-11-25T14:30:00Z", [123])]:
        chart(db, "NVDA.US", cached_at, [123])
        retry, = client.get("/v1/quotes/sparklines", params={"ids": "NVDA.US"}).json()["items"]
        assert retry["points"] == expected
    assert sorted(calls) == ["AAPL.US", "NVDA.US"]


def test_saturated_pool_skips_new_symbols_until_a_slot_is_free(client, monkeypatch):
    monkeypatch.setattr(sparklines, "MAX_INFLIGHT", 1)
    monkeypatch.setattr(sparklines, "BATCH_TIMEOUT", 0.1)
    release = Event()
    calls = []

    def session(self, instrument, day):
        calls.append(instrument["id"])
        release.wait(5)
        return [], None

    monkeypatch.setattr(HistoryService, "get_session_history", session)
    try:
        page = client.get("/v1/quotes/sparklines", params={"ids": "NVDA.US,AAPL.US,TSLA.US"}).json()
        assert [i["points"] for i in page["items"]] == [[], [], []]
        assert calls == ["NVDA.US"]
    finally:
        release.set()


@pytest.mark.parametrize(("market", "now", "day"), [
    ("US", "2026-11-26T16:00:00Z", "2026-11-25"),  # Thanksgiving
    ("US", "2026-11-27T14:00:00Z", "2026-11-25"),  # before Friday open
    ("US", "2026-11-27T18:30:00Z", "2026-11-27"),  # after an early close
    ("A", "2026-11-29T04:00:00Z", "2026-11-27"),
    ("HK", "2026-11-25T04:30:00Z", "2026-11-25"),  # lunch
])
def test_latest_session_uses_exchange_local_calendar(market, now, day):
    assert latest_opened_session(market, parse_datetime(now)) == date.fromisoformat(day)


def test_holiday_requests_specific_session_when_one_day_feed_is_empty(db):
    requests = []
    def get(request):
        params = request.url.params
        requests.append(dict(params))
        stamps = [] if "range" in params else [int(parse_datetime("2026-11-25T20:55:00Z").timestamp())]
        return httpx.Response(200, json={"chart": {"result": [{"timestamp": stamps, "meta": {"chartPreviousClose": 95},
                              "indicators": {"quote": [{"close": [100]}]}}]}})

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        history = HistoryService(db, QuoteService(db, http))
        instrument = db.get_instrument("NVDA.US")
        points, prev = history.get_session_history(instrument, date(2026, 11, 25))
        assert points == [{"t": "2026-11-25T20:55:00Z", "p": 100, "v": None}] and prev == 95
        assert history.get_history(instrument, "1d")["points"] == points
    assert len(requests) == 2
    assert int(requests[-1]["period1"]) == parse_datetime("2026-11-25T05:00:00Z").timestamp()
    assert int(requests[-1]["period2"]) == parse_datetime("2026-11-26T05:00:00Z").timestamp()


def test_long_closure_reuses_only_matching_session_from_stale_history(db):
    chart(db, "NVDA.US", "2026-11-27T14:30:00Z", [101])
    with db.connect() as conn:
        conn.execute("UPDATE history_cache SET fetched_at=?", (isoformat(utc_now() - timedelta(days=3)),))
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as http:
        service = HistoryService(db, QuoteService(db, http))
        instrument = db.get_instrument("NVDA.US")
        assert service.get_session_history(instrument, date(2026, 11, 27))[0][0]["p"] == 101
        assert service.get_session_history(instrument, date(2026, 11, 30)) == ([], None)
