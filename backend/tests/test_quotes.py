from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from app.db import Database
from app.eastmoney import RequestSpacing
from app.indices import get_index_instrument
from app.markets import market_status, quote_cutoff
from app.quotes import QuoteService, parse_tencent
from app.timeutil import isoformat, parse_datetime, utc_now


A_SAMPLE = "v_sh600519=\"1~贵州茅台~600519~1500.10~1490.00~1495.00~12345~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261124093000~10.10~0.68~1501.00~1488.00~0~12345~1850000~0\";"
HK_SAMPLE = "v_hk00700=\"100~腾讯控股~00700~600.000~595.000~598.000~23456~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261124160000~5.000~0.84~601.000~594.000~0~23456~14000000~0\";"
US_SAMPLE = "v_usNVDA=\"200~英伟达~NVDA~180.50~178.00~179.00~34567~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261123160000~2.50~1.40~181.00~177.00~0~34567~6200000~0\";"


def test_parse_tencent_fixed_samples() -> None:
    payload = "\n".join([A_SAMPLE, HK_SAMPLE, US_SAMPLE]).encode("gbk")
    quotes = parse_tencent(payload)
    assert set(quotes) == {"600519.SH", "00700.HK", "NVDA.US"}
    a = quotes["600519.SH"]
    assert a["last"] == 1500.10
    assert a["prev_close"] == 1490.0
    assert (a["open"], a["high"], a["low"]) == (1495.0, 1501.0, 1488.0)
    assert a["change"] == 10.10
    assert a["change_pct"] == 0.68
    assert a["volume"] == 1234500
    assert a["turnover"] == 18500000000
    assert a["as_of"] == "2026-11-24T01:30:00Z"
    hk = quotes["00700.HK"]
    assert (hk["open"], hk["high"], hk["low"]) == (598.0, 601.0, 594.0)
    assert hk["as_of"] == "2026-11-24T08:00:00Z"
    us = quotes["NVDA.US"]
    assert (us["open"], us["high"], us["low"]) == (179.0, 181.0, 177.0)
    assert us["change_pct"] == 1.40


def test_quotes_response_keeps_session_prices_nullable(client, db, monkeypatch) -> None:
    now = parse_datetime("2026-11-24T01:30:05Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    a = A_SAMPLE.replace("~1495.00~", "~0~").replace("~1488.00~", "~--~")
    monkeypatch.setattr(QuoteService, "_tencent", lambda self, items: parse_tencent(a))
    db.cache_quote({"instrument_id": "NVDA.US", "last": 180.5, "as_of": "2026-11-23T21:00:00Z", "delay_seconds": 15})

    client.app.state.quotes.refresh_quotes([db.get_instrument("600519.SH")])
    response = client.get("/v1/quotes", params={"instrument_ids": "600519.SH,NVDA.US"})
    assert response.status_code == 200
    a, us = response.json()["items"]
    assert (a["open"], a["high"], a["low"]) == (None, 1501.0, None)
    assert (us["open"], us["high"], us["low"]) == (None, None, None)


@pytest.mark.parametrize(("instrument", "data", "expected"), [
    (
        {"id": "600519.SH", "market": "A", "symbol": "600519", "currency": "CNY"},
        {"f43": 146000, "f44": 146326, "f45": 142000, "f46": 142500, "f59": 2},
        (1460.0, 1425.0, 1463.26, 1420.0),
    ),
    (
        {"id": "00700.HK", "market": "HK", "symbol": "00700", "currency": "HKD"},
        {"f43": 341600, "f44": 353000, "f45": 340000, "f46": 352000},
        (341.6, 352.0, 353.0, 340.0),
    ),
    (
        {"id": "510300.SH", "market": "A", "symbol": "510300", "currency": "CNY"},
        {"f43": 4033, "f44": 4084, "f45": "-", "f59": 3},
        (4.033, None, 4.084, None),
    ),
])
def test_eastmoney_fallback_scales_session_prices(db, monkeypatch, instrument, data, expected) -> None:
    monkeypatch.setattr("app.quotes.akshare_spacing", RequestSpacing())

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"qt.gtimg.cn", "hq.sinajs.cn"}:
            return httpx.Response(200)
        if request.url.host == "query1.finance.yahoo.com":
            return httpx.Response(503)
        assert request.url.host == "push2.eastmoney.com"
        assert {"f44", "f45", "f46", "f59"} <= set(request.url.params["fields"].split(","))
        return httpx.Response(200, json={"data": data})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        quotes = QuoteService(db, client)
        quotes.refresh_quotes([instrument])
        quote, = quotes.get_quotes([instrument])
        assert (quote["last"], quote["open"], quote["high"], quote["low"]) == expected
        cached, = quotes.get_quotes([instrument])
        assert cached == quote


@pytest.mark.parametrize("latest_day", [23, 24])
def test_yahoo_fallback_uses_open_from_matching_trading_day(db, latest_day, monkeypatch) -> None:
    monkeypatch.setattr("app.quotes.utc_now", lambda: parse_datetime("2026-11-24T18:00:05Z"))
    instrument = {"id": "NVDA.US", "market": "US", "symbol": "NVDA", "currency": "USD"}
    quote_timestamp = datetime(2026, 11, 24, 18, tzinfo=timezone.utc).timestamp()
    candle_timestamp = datetime(2026, 11, latest_day, 14, 30, tzinfo=timezone.utc).timestamp()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200)
        assert request.url.host == "query1.finance.yahoo.com"
        return httpx.Response(200, json={"chart": {"result": [{
            "meta": {"regularMarketPrice": 153.17, "regularMarketTime": quote_timestamp, "regularMarketDayHigh": 159.92},
            "timestamp": [candle_timestamp],
            "indicators": {"quote": [{"open": [159.06], "high": [159.919998], "low": [150.50]}]},
        }]}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        quotes = QuoteService(db, client, finnhub_api_key=uuid4().hex)
        quotes.refresh_quotes([instrument])
        quote, = quotes.get_quotes([instrument])
    assert (quote["open"], quote["high"], quote["low"]) == (
        159.06 if latest_day == 24 else None, 159.92, 150.5 if latest_day == 24 else None,
    )


def test_finnhub_fallback_keeps_token_out_of_request_url(db) -> None:
    instrument = {"id": "NVDA.US", "market": "US", "symbol": "NVDA", "currency": "USD"}
    api_key = uuid4().hex

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200)
        if request.url.host == "query1.finance.yahoo.com":
            return httpx.Response(429)
        assert request.url.host == "finnhub.io"
        assert request.url.path == "/api/v1/quote"
        assert request.url.params == httpx.QueryParams({"symbol": "NVDA"})
        assert request.headers["X-Finnhub-Token"] == api_key
        return httpx.Response(200, json={"c": 153.17, "o": 159.10, "h": 159.92, "l": 0, "t": int(utc_now().timestamp())})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        quotes = QuoteService(db, client, finnhub_api_key=api_key)
        quotes.refresh_quotes([instrument])
        quote, = quotes.get_quotes([instrument])
    assert (quote["last"], quote["open"], quote["high"], quote["low"]) == (153.17, 159.1, 159.92, None)
    assert db.source_health()["yahoo_quotes"]["error_count"] == 1
    assert db.source_health()["finnhub_quotes"]["last_success_at"] is not None


def test_finnhub_fallback_does_not_follow_redirects(db) -> None:
    instrument = {"id": "NVDA.US", "market": "US", "symbol": "NVDA", "currency": "USD"}
    requested_hosts = []

    def handle(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        requested_hosts.append(host)
        if host == "qt.gtimg.cn":
            return httpx.Response(200)
        if host == "finnhub.io":
            return httpx.Response(302, headers={"location": "https://example.com/quote"})
        return httpx.Response(429)

    with httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        quotes = QuoteService(db, client, finnhub_api_key=uuid4().hex)
        quotes.refresh_quotes([instrument])
        result = quotes.get_quotes([instrument])
    assert requested_hosts == ["qt.gtimg.cn", "query1.finance.yahoo.com", "finnhub.io"]
    assert result == []
    assert db.source_health()["finnhub_quotes"]["error_count"] == 1


def test_partial_response_with_unusable_timestamp_and_missing_vendor_fields(client, db, monkeypatch):
    monkeypatch.setattr("app.quotes.utc_now", lambda: parse_datetime("2026-11-25T02:00:03Z"))
    malformed = {"instrument_id": "NVDA.US", "last": 12, "as_of": "unknown", "delay_seconds": 15}
    with db.connect() as conn:
        conn.execute("INSERT INTO quotes_cache(instrument_id,source,payload_json,fetched_at) VALUES(?,?,?,?)",
                     ("NVDA.US", "unknown", json.dumps(malformed), isoformat(utc_now())))
    monkeypatch.setattr(QuoteService, "_tencent", lambda self, items: parse_tencent(
        A_SAMPLE.replace("20261124093000", "--")))
    monkeypatch.setattr("app.quotes.fetch_sina_batch", lambda client, batch: {})
    monkeypatch.setattr(QuoteService, "_eastmoney", lambda self, item: {
        "instrument_id": item["id"], "last": 10, "volume": "-", "turnover": "NaN",
        "as_of": "2026-11-24T08:00:00Z", "delay_seconds": 900,
    })
    monkeypatch.setattr(QuoteService, "_yahoo", lambda self, item: None)
    client.app.state.quotes.refresh_quotes(list(db.get_instruments(["600519.SH", "NVDA.US", "00700.HK"]).values()))
    for _ in range(2):
        response = client.get("/v1/quotes", params={"instrument_ids": "600519.SH,NVDA.US,00700.HK"})
        assert response.status_code == 200
        a, hk = response.json()["items"]
        assert (a["instrument_id"], a["last"], a["stale"]) == ("600519.SH", 10, True)
        assert (hk["instrument_id"], hk["volume"], hk["turnover"]) == ("00700.HK", None, None)


def test_parse_tencent_live_hk_us_formats() -> None:
    hk = HK_SAMPLE.replace("20261124160000", "2026/11/24 16:00:00")
    us = US_SAMPLE.replace("~NVDA~", "~NVDA.OQ~").replace("20261123160000", "2026-11-23 16:00:00")
    etf = us.replace("v_usNVDA", "v_usSPY").replace("NVDA.OQ", "SPY.AM")
    quotes = parse_tencent("\n".join([hk, us, etf]).encode("gbk"))
    assert quotes["00700.HK"]["as_of"] == "2026-11-24T08:00:00Z"
    assert quotes["NVDA.US"]["as_of"] == "2026-11-23T21:00:00Z"
    assert quotes["NVDA.US"]["volume"] == 34567
    assert quotes["SPY.US"]["volume"] == 34567


def test_hstech_falls_back_to_the_hong_kong_index(db):
    def get(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200)
        assert request.url.path == "/v8/finance/chart/HSTECH.HK"
        assert request.url.params["range"] == "1d"
        return httpx.Response(200, json={"chart": {"result": [{"meta": {
            "regularMarketPrice": 3378.26, "chartPreviousClose": 3400, "regularMarketTime": int(utc_now().timestamp()),
        }}]}})

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        service = QuoteService(db, http)
        items = [get_index_instrument("HSTECH.HK")]
        service.refresh_quotes(items)
        tick, = service.get_quotes(items)
        assert (tick["instrument_id"], tick["last"], tick["prev_close"]) == ("HSTECH.HK", 3378.26, 3400)


def test_market_sessions_and_weekends() -> None:
    a_open = datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)
    assert market_status("A", a_open)[0] == "open"
    assert market_status("HK", a_open)[0] == "open"
    us_pre = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    assert market_status("US", us_pre)[0] == "pre"
    us_post = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
    assert market_status("US", us_post)[0] == "post"
    saturday = datetime(2026, 11, 21, 2, 0, tzinfo=timezone.utc)
    assert market_status("A", saturday)[0] == "closed"
    assert market_status("A", a_open, {"2026-11-23"})[0] == "holiday"


@pytest.mark.parametrize(("market", "now", "oldest_fresh"), [
    ("A", "2026-11-24T04:30:00Z", "2026-11-24T03:15:00Z"),   # lunch
    ("A", "2026-11-24T05:06:00Z", "2026-11-24T03:21:00Z"),
    ("HK", "2026-11-24T05:15:00Z", "2026-11-24T04:00:00Z"),
    ("HK", "2026-12-28T01:35:00Z", "2026-12-24T03:50:00Z"),  # half-day, Christmas and weekend
    ("US", "2026-11-27T14:40:00Z", "2026-11-25T20:55:00Z"),  # Thanksgiving
    ("US", "2026-11-29T18:00:00Z", "2026-11-27T17:45:00Z"),  # early close
    ("US", "2026-03-09T13:40:00Z", "2026-03-06T20:55:00Z"),  # DST transition
])
def test_quote_cutoff_uses_only_regular_trading_minutes(market, now, oldest_fresh):
    assert quote_cutoff(market, parse_datetime(now), None) == parse_datetime(oldest_fresh)


def test_batch_preserves_successes_and_marks_only_failed_cached_quotes(db, monkeypatch):
    now = parse_datetime("2026-11-24T01:45:02Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    ids = ["600519.SH", "NVDA.US", "00700.HK", "AAPL.US"]
    instruments = db.get_instruments(ids)
    db.cache_quote({"instrument_id": "NVDA.US", "last": 150, "delay_seconds": 15, "as_of": now.isoformat()})
    with db.connect() as conn:
        conn.execute("UPDATE quotes_cache SET fetched_at='2000-01-01T00:00:00Z'")
    monkeypatch.setattr("app.quotes.akshare_spacing", RequestSpacing())

    def handle(request):
        if request.url.host == "qt.gtimg.cn":
            broken_hk = HK_SAMPLE.replace("~600.000~", "~--~")
            return httpx.Response(200, content=(A_SAMPLE + "\n" + broken_hk).encode("gbk"))
        if request.url.host == "hq.sinajs.cn":
            return httpx.Response(200)
        if request.url.host == "push2.eastmoney.com":
            return httpx.Response(503)
        assert request.url.host == "query1.finance.yahoo.com"
        if request.url.path.endswith("/0700.HK"):
            return httpx.Response(404)
        if request.url.path.endswith("/NVDA"):
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={"chart": {"result": [{"meta": {
            "regularMarketPrice": 220, "regularMarketTime": int(now.timestamp()),
        }}]}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        service = QuoteService(db, client)
        items = [instruments[key] for key in ids]
        service.refresh_quotes(items)
        result = service.get_quotes(items)
        health = db.source_health()["tencent_quotes"]
        assert (health["error_count"], health["consecutive_failures"], health["status"]) == (1, 0, "ok")
        assert [(item["instrument_id"], item["stale"]) for item in result] == [
            ("600519.SH", False), ("NVDA.US", True), ("AAPL.US", False),
        ]
        assert result[1]["as_of"] == now.isoformat()
        # Cross the feed deadline without running another refresh.
        now = now.replace(second=6)
        assert service.get_quotes([instruments["600519.SH"]])[0]["stale"] is True


@pytest.mark.parametrize(("endpoint", "field", "key"), [
    ("/v1/quotes?instrument_ids=600519.SH", "items", "600519.SH"),
    ("/v1/watchlist/quotes", "items", "600519.SH"),
    ("/v1/market-overview", "indices", "000001.SH"),
])
def test_endpoints_serve_stale_cache_after_batch_timeout(client, db, monkeypatch, endpoint, field, key):
    def timeout(*args):
        raise httpx.ReadTimeout("timeout")
    monkeypatch.setattr("app.quotes.fetch_tencent_batch", timeout)
    monkeypatch.setattr("app.quotes.fetch_sina_batch", timeout)
    for method in ("_eastmoney", "_yahoo"):
        monkeypatch.setattr(QuoteService, method, timeout)
    db.cache_quote({"instrument_id": key, "last": 150, "as_of": isoformat(utc_now()), "delay_seconds": 5})
    with db.connect() as conn:
        conn.execute("UPDATE quotes_cache SET fetched_at='2000-01-01T00:00:00Z'")
    client.app.state.quotes.refresh_quotes([db.get_instrument(key) or get_index_instrument(key)])
    result = client.get(endpoint)
    assert result.status_code == 200
    quote, = result.json()[field]
    assert (quote["instrument_id"], quote["stale"], quote["last"]) == (key, True, 150)


def test_parse_tencent_index_ids_and_codes() -> None:
    sh = A_SAMPLE.replace("v_sh600519", "v_sh000001").replace("~600519~", "~000001~")
    hstech = HK_SAMPLE.replace("v_hk00700", "v_hkHSTECH").replace("~00700~", "~HSTECH~")
    ixic = US_SAMPLE.replace("v_usNVDA", "v_usIXIC").replace("~NVDA~", "~.IXIC~")
    dji = US_SAMPLE.replace("v_usNVDA", "v_usDJI").replace("~NVDA~", "~.DJI~")
    spx = US_SAMPLE.replace("v_usNVDA", "v_usINX").replace("~NVDA~", "~.INX~")

    quotes = parse_tencent("\n".join([sh, hstech, ixic, dji, spx]).encode("gbk"))

    assert set(quotes) == {"000001.SH", "HSTECH.HK", "IXIC.US", "DJI.US", "SPX.US"}
    assert quotes["000001.SH"]["last"] == 1500.10
    assert quotes["SPX.US"]["change_pct"] == 1.40


def test_quote_cutoff_allows_known_feed_delay():
    now = parse_datetime("2026-11-25T06:40:00Z")  # 14:40 HKT, HK session open
    plain = quote_cutoff("HK", now, None)
    delayed = quote_cutoff("HK", now, None, 900)
    assert plain == parse_datetime("2026-11-25T06:25:00Z")
    assert delayed == parse_datetime("2026-11-25T06:10:00Z")


@pytest.mark.parametrize(("legacy_as_of", "fetched_at", "expected"), [
    ("2026-11-24T07:00:00Z", "2026-11-25T01:59:51Z", 1511),  # Dated but expired at the original write.
    ("2026-11-25T01:59:50.987654Z", "2026-11-25T01:59:51Z", 1500.10),  # Undated, with a recent receipt.
    ("2026-11-24T04:00:30Z", "2026-11-24T04:30:30Z", 1500.10),  # Half an hour elapsed during lunch.
])
def test_refresh_compares_legacy_stale_cache_to_a_dated_trade(db, monkeypatch, legacy_as_of, fetched_at, expected):
    now = parse_datetime("2026-11-25T02:00:03Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    item = db.get_instrument("600519.SH")
    payload = {"instrument_id": item["id"], "as_of": legacy_as_of, "stale": True, "last": 1511, "delay_seconds": 5}
    with db.connect() as conn:
        conn.execute("DROP TABLE quotes_cache")
        conn.execute("CREATE TABLE quotes_cache(instrument_id TEXT PRIMARY KEY,payload_json TEXT,fetched_at TEXT)")
        conn.execute("INSERT INTO quotes_cache VALUES(?,?,?)", (item["id"], json.dumps(payload), fetched_at))
    db = Database(db.path)
    legacy, = db.quote_candidates([item["id"]])
    assert (legacy["source"], legacy["fetched_at"]) == ("unknown", fetched_at)

    def get(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200, content=A_SAMPLE.encode("gbk"))
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes([item])
        quote, = service.get_quotes([item])
    assert (quote["last"], quote["stale"]) == (expected, True)
