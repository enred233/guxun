import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx
from fastapi.testclient import TestClient

from app import collectors
from app.db import Database
from app.eastmoney import RequestSpacing
from app.history import HistoryService
from app.main import create_app
from app.quotes import QuoteService
from app.timeutil import isoformat, parse_datetime, utc_now
from conftest import settings_for


def test_backoff_caps_persists_and_allows_one_probe(db, monkeypatch):
    clock = [utc_now()]
    monkeypatch.setattr("app.db.utc_now", lambda: clock[0])
    db.record_source_success("upstream")
    for _ in range(4):
        assert db.begin_source_attempt("upstream")
        db.record_source_error("upstream", ValueError("private payload"))
    assert db.source_health()["upstream"]["status"] == "degraded"

    for count, minutes in enumerate([5, 10, 20, 40, 60, 60], start=5):
        db.record_source_error("upstream", TimeoutError())
        health = db.source_health()["upstream"]
        assert health["status"] == "cooling"
        assert health["consecutive_failures"] == health["error_count"] == count
        assert parse_datetime(health["cooldown_until"]) == clock[0] + timedelta(minutes=minutes)
        db = Database(db.path)
        assert not db.begin_source_attempt("upstream")
        clock[0] += timedelta(minutes=minutes)
        assert db.source_health()["upstream"]["status"] == "down"
        with ThreadPoolExecutor(8) as pool:
            assert sum(pool.map(db.begin_source_attempt, ["upstream"] * 16)) == 1

    clock[0] += timedelta(minutes=3)  # Recover a lost probe worker.
    assert db.begin_source_attempt("upstream")
    db.record_source_success("upstream")
    assert db.source_health()["upstream"] == {
        "status": "ok", "last_success_at": isoformat(clock[0]), "error_count": 10,
        "consecutive_failures": 0, "cooldown_until": None, "last_error": None,
    }
    for _ in range(5):
        db.record_source_error("upstream")
    assert parse_datetime(db.source_health()["upstream"]["cooldown_until"]) == clock[0] + timedelta(minutes=5)


def test_legacy_cleanup_requires_age_and_absence_from_configuration(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    clock = [utc_now()]
    monkeypatch.setattr("app.db.utc_now", lambda: clock[0])
    old = isoformat(clock[0] - timedelta(days=2))
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE source_health(name TEXT PRIMARY KEY,last_success_at TEXT,error_count INTEGER DEFAULT 0)")
        conn.executemany("INSERT INTO source_health VALUES(?,?,?)", [
            ("Google News:00700.HK", old, 0), ("Google News 港股:00700.HK", old, 0),
            ("finnhub_quotes", old, 0), ("Reddit r/stocks", None, 24), ("eastmoney_quotes", None, 30990),
            ("sina_quotes", old, 0),
        ])
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES('source_success:Google News:00700.HK',?)", (old,))

    db = Database(path)
    settings = settings_for(tmp_path, "test-server")
    for expected_reddit in (True, False):
        with TestClient(create_app(settings, db=Database(path), enable_background=False)) as client:
            # Recent activity keeps an unconfigured source visible for diagnosis.
            db.record_source_error("retired-recent", RuntimeError("secret payload"))
            info = client.get("/v1/server-info", headers={"X-Api-Token": settings.api_token})
            assert info.status_code == 200
            sources = info.json()["sources"]
            assert "Google News:00700.HK" not in sources and "finnhub_quotes" not in sources
            assert sources["Google News 港股:00700.HK"]["status"] == "ok"
            assert sources["retired-recent"]["last_error"] == "RuntimeError"
            assert sources["eastmoney_quotes"]["error_count"] == 30990
            assert sources["eastmoney_quotes"]["consecutive_failures"] == 0
            assert sources["sina_quotes"]["status"] == "ok"
            assert ("Reddit r/stocks" in sources) == expected_reddit
            assert "secret payload" not in info.text
        clock[0] += timedelta(days=1, seconds=1)


def test_quote_cooling_skips_to_next_live_source_and_sanitizes_errors(db):
    calls = []
    for _ in range(5):
        db.record_source_error("tencent_quotes")
    instrument = dict(id="BRK.B.US", symbol="BRK.B", market="US", currency="USD")

    def get(request):
        calls.append(request.url.host)
        if request.url.host == "query1.finance.yahoo.com":
            assert request.url.path.endswith("/BRK-B")
            assert request.url.params["range"] == "1d"
            private = httpx.Request("GET", "https://example.com/private?token=hidden-value")
            raise httpx.HTTPStatusError("hidden-value", request=private, response=httpx.Response(429, request=private))
        assert request.url.host == "finnhub.io"
        return httpx.Response(200, json={"c": 470, "t": int(utc_now().timestamp())})

    with httpx.Client(transport=httpx.MockTransport(get)) as http:
        service = QuoteService(db, http, finnhub_api_key="fixture")
        for _ in range(7):
            service.refresh_quotes([instrument])
            assert service.get_quotes([instrument])[0]["last"] == 470
    assert calls.count("finnhub.io") == 7 and calls.count("query1.finance.yahoo.com") == 5
    health = db.source_health()
    assert health["yahoo_quotes"]["last_error"] == "HTTP 429"
    assert "hidden-value" not in str(health)
    assert health["tencent_quotes"]["error_count"] == health["yahoo_quotes"]["error_count"] == 5


def test_quote_skips_busy_eastmoney_without_blocking_or_charging_a_failure(db, monkeypatch):
    spacing = RequestSpacing()
    monkeypatch.setattr("app.quotes.akshare_spacing", spacing)
    db.record_source_error("tencent_quotes")
    instrument = db.get_instrument("00700.HK")
    calls = []

    def get(request):
        calls.append(request.url.host)
        if request.url.host in {"qt.gtimg.cn", "hq.sinajs.cn"}:
            return httpx.Response(200)
        assert request.url.path.endswith("/0700.HK")
        return httpx.Response(200, json={"chart": {"result": [{"meta": {
            "regularMarketPrice": 350, "regularMarketTime": int(utc_now().timestamp()),
        }}]}})

    with spacing.lock, httpx.Client(transport=httpx.MockTransport(get)) as http:
        service = QuoteService(db, http)
        service.refresh_quotes([instrument])
        assert service.get_quotes([instrument])[0]["last"] == 350
    assert calls == ["qt.gtimg.cn", "hq.sinajs.cn", "query1.finance.yahoo.com"]
    assert "eastmoney_quotes" not in db.source_health()


def test_history_skip_includes_dated_sparkline_fallback(db):
    for source in ("tencent_history", "yahoo_history"):
        for _ in range(5):
            db.record_source_error(source)
    calls = []
    with httpx.Client(transport=httpx.MockTransport(lambda req: calls.append(req) or httpx.Response(503))) as http:
        service = HistoryService(db, QuoteService(db, http))
        assert service.get_session_history(db.get_instrument("00700.HK"), date(2026, 11, 25)) == ([], None)
    assert calls == []
    assert all(row["error_count"] == 5 for row in db.source_health().values())


def test_collectors_skip_only_failed_source_then_recover(db, monkeypatch):
    clock = [utc_now()]
    monkeypatch.setattr("app.db.utc_now", lambda: clock[0])
    calls = []

    def flaky():
        calls.append("flaky")
        if calls.count("flaky") <= 5:
            raise httpx.ConnectError("unreachable")
        return []

    monkeypatch.setattr(collectors, "_regular_tasks", lambda *_: {
        "flaky": flaky, "available": lambda: calls.append("available") or [],
    })
    for _ in range(7):
        assert collectors.collect_news([], group="regular", db=db)[1] == ["available"]
    assert calls.count("flaky") == 5 and calls.count("available") == 7
    assert db.source_health()["flaky"]["last_error"] == "ConnectError"
    clock[0] += timedelta(minutes=5)
    assert set(collectors.collect_news([], group="regular", db=db)[1]) == {"available", "flaky"}
    assert db.source_health()["flaky"]["status"] == "ok"
