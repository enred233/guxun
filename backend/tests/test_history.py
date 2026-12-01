from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from app.history import HistoryService
from app.quotes import QuoteService
from app.timeutil import isoformat, utc_now


def _yahoo_points() -> httpx.Response:
    return httpx.Response(200, json={"chart": {"result": [{
        "timestamp": [1795530600, 1795530900],
        "indicators": {"quote": [{"close": [153, 154], "volume": [500, 520]}]},
        "meta": {"chartPreviousClose": 152},
    }]}})


@pytest.mark.parametrize(("range_name", "window", "interval"), [
    ("1d", "1d", "5m"), ("5d", "5d", "15m"), ("1m", "1mo", "1d"),
    ("6m", "6mo", "1d"), ("1y", "1y", "1d"),
])
def test_us_history_uses_yahoo_only_and_caches_success(db, range_name, window, interval):
    instrument = {**db.get_instrument("NVDA.US"), "id": "BRK.B.US", "symbol": "BRK.B"}
    calls = []

    def get(request):
        calls.append(request)
        return _yahoo_points()

    db.record_source_error("tencent_history")
    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        history = HistoryService(db, QuoteService(db, http))
        result = history.get_history(instrument, range_name)
        assert result == history.get_history(instrument, range_name)

    request, = calls
    assert request.url.host == "query1.finance.yahoo.com"
    assert request.url.path == "/v8/finance/chart/BRK-B"
    assert dict(request.url.params) == {"range": window, "interval": interval}
    assert result["range"] == range_name
    assert [point["p"] for point in result["points"]] == [153, 154]
    assert result["prev_close"] == 152
    health = db.source_health()
    assert health["tencent_history"]["last_success_at"] is None
    assert health["tencent_history"]["error_count"] == 1
    assert health["yahoo_history"]["last_success_at"]


def test_cn_history_preserves_tencent_minute_route_and_local_date(db):
    def get(request):
        assert request.url.host == "web.ifzq.gtimg.cn"
        assert request.url.path == "/appstock/app/minute/query"
        assert request.url.params["code"] == "sh600519"
        return httpx.Response(200, json={"data": {"sh600519": {
            "data": {"date": "20261124", "data": ["0930 1202 75"]},
            "qt": {"sh600519": ["", "", "", "1202", "1201"]},
        }}})

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        history = HistoryService(db, QuoteService(db, http))
        result = history.get_history(db.get_instrument("600519.SH"), "1d")
    assert result["points"] == [{"t": "2026-11-24T01:30:00Z", "p": 1202, "v": 75}]
    assert result["prev_close"] == 1201
    assert set(db.source_health()) == {"tencent_history"}


def test_hk_history_falls_back_when_tencent_omits_session_date(db):
    hosts = []

    def get(request):
        hosts.append(request.url.host)
        if request.url.host == "web.ifzq.gtimg.cn":
            return httpx.Response(200, json={"code": 0, "data": {"hk00700": {
                "data": {"date": "", "data": ["0930 449 75"]},
            }}})
        assert request.url.path == "/v8/finance/chart/0700.HK"
        return _yahoo_points()

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        history = HistoryService(db, QuoteService(db, http))
        result = history.get_history(db.get_instrument("00700.HK"), "1d")
    assert hosts == ["web.ifzq.gtimg.cn", "query1.finance.yahoo.com"]
    assert [point["p"] for point in result["points"]] == [153, 154]
    assert db.source_health()["tencent_history"]["error_count"] == 1


def test_history_serves_last_valid_chart_during_upstream_failure(db):
    instrument = db.get_instrument("NVDA.US")
    valid = {"instrument_id": "NVDA.US", "range": "1d", "currency": "USD", "prev_close": 152,
             "points": [{"t": "2026-11-24T14:30:00Z", "p": 153, "v": 500}]}
    db.cache_history("NVDA.US:1d", valid)
    fetched_at = isoformat(utc_now() - timedelta(minutes=2))
    with db.connect() as conn:
        conn.execute("UPDATE history_cache SET fetched_at=?", (fetched_at,))

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as http:
        history = HistoryService(db, QuoteService(db, http))
        assert history.get_history(instrument, "1d") == valid
    with db.connect() as conn:
        assert conn.execute("SELECT fetched_at FROM history_cache").fetchone()[0] == fetched_at
    assert db.source_health() == {"yahoo_history": {"last_success_at": None, "error_count": 1,
        "consecutive_failures": 1, "last_error": "HTTP 503", "cooldown_until": None, "status": "down"}}
