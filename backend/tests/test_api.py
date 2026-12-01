from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import __version__
from app.db import Database
from app.history import HistoryService
from app.main import create_app
from app.quotes import QuoteService
from conftest import settings_for


def quote(instrument_id: str, currency: str, change_pct: float) -> dict:
    return {
        "instrument_id": instrument_id, "last": 100.0, "change": 1.0, "change_pct": change_pct,
        "volume": 1234.0, "turnover": 5678.0, "prev_close": 99.0, "currency": currency,
        "as_of": "2026-11-24T02:00:00Z", "delay_seconds": 5, "market_status": "open",
    }


def test_public_health_and_market_status(client: TestClient) -> None:
    health = client.get("/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    markets = client.get("/v1/market-status")
    assert markets.status_code == 200
    assert {item["market"] for item in markets.json()["markets"]} == {"A", "HK", "US"}
    assert client.get("/v1/server-info").status_code == 401


def test_server_info_requires_a_token_when_mounted(db: Database, tmp_path: Path) -> None:
    parent = FastAPI()
    parent.mount("/api", create_app(settings_for(tmp_path), db=db, enable_background=False))
    with TestClient(parent) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/server-info").status_code == 401


def test_authenticated_server_info_reports_persisted_source_status(db: Database, tmp_path: Path) -> None:
    settings = settings_for(tmp_path, "test-token")
    settings.public_url_file.write_text("https://example.net/private?token=private-token", encoding="utf-8")
    db.record_source_error("tencent_quotes")
    db.record_source_success("tencent_quotes")
    db.record_source_error("tencent_quotes")
    db.record_source_error("yahoo_history")
    app = create_app(settings, db=Database(db.path), enable_background=False)
    with TestClient(app) as client:
        assert client.get("/v1/server-info").status_code == 401
        response = client.get("/v1/server-info", headers={"X-Api-Token": "test-token"})
        assert response.status_code == 200
        info = response.json()
        assert info["version"] == __version__
        assert info["scorer"] == "heuristic"
        assert info["scorer_cooldown_seconds"] == 0
        assert info["rescore_queue_length"] == info["translation_queue_length"] == info["news_count_24h"] == 0
        assert info["public_url"] == "https://example.net"
        assert info["sources"]["tencent_quotes"]["error_count"] == 2
        assert info["sources"]["tencent_quotes"]["last_success_at"].endswith("Z")
        assert info["sources"]["tencent_quotes"]["status"] == "degraded"
        assert info["sources"]["yahoo_history"] == {"last_success_at": None, "error_count": 1,
            "consecutive_failures": 1, "last_error": "No usable data", "cooldown_until": None, "status": "down"}
        assert "test-token" not in response.text
        assert str(tmp_path) not in response.text


def test_instrument_search_detail_and_pagination(client: TestClient) -> None:
    response = client.get("/v1/instruments", params={"q": "英伟达"})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == ["NVDA.US"]
    page = client.get("/v1/instruments", params={"limit": 2})
    assert page.json()["next_cursor"] == "2"
    second = client.get("/v1/instruments", params={"limit": 2, "cursor": "2"})
    assert second.status_code == 200
    assert len(second.json()["items"]) == 2
    detail = client.get("/v1/instruments/00700.HK")
    assert detail.status_code == 200
    assert detail.json()["hk_stock_connect"] is True
    assert client.get("/v1/instruments", params={"cursor": "bad"}).status_code == 400
    assert client.get("/v1/instruments/none.US").status_code == 404


def test_watchlist_crud_and_hk_connect_validation(client: TestClient) -> None:
    response = client.get("/v1/watchlist")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 7
    added = client.post("/v1/watchlist/items", json={"instrument_id": "000001.SZ"})
    assert added.status_code == 201
    assert added.json()["instrument"]["name_zh"] == "平安银行"
    duplicate = client.post("/v1/watchlist/items", json={"instrument_id": "000001.SZ"})
    assert duplicate.status_code == 409
    rejected = client.post("/v1/watchlist/items", json={"instrument_id": "00007.HK"})
    assert rejected.status_code == 422
    assert rejected.json()["error"] == "not_stock_connect"
    assert client.delete("/v1/watchlist/items/000001.SZ").status_code == 204
    assert client.delete("/v1/watchlist/items/000001.SZ").status_code == 404


def test_quotes_watchlist_quotes_and_history(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(QuoteService, "get_quotes", lambda self, items: [quote(item["id"], item["currency"], 1.25) for item in items])
    monkeypatch.setattr(HistoryService, "get_history", lambda self, item, range_name: {
        "instrument_id": item["id"], "range": range_name, "prev_close": 99.0,
        "currency": item["currency"], "points": [{"t": "2026-11-24T01:30:00Z", "p": 100.0, "v": 100.0}],
    })
    response = client.get("/v1/quotes", params={"instrument_ids": "600519.SH,00700.HK,NVDA.US"})
    assert response.status_code == 200
    assert len(response.json()["items"]) == 3
    assert response.json()["items"][0]["change_pct"] == 1.25
    assert response.json()["items"][0]["stale"] is False
    watch = client.get("/v1/watchlist/quotes")
    assert watch.status_code == 200
    assert len(watch.json()["items"]) == 7
    history = client.get("/v1/quotes/NVDA.US/history", params={"range": "5d"})
    assert history.status_code == 200
    assert history.json()["range"] == "5d"
    assert len(history.json()["points"]) == 1
    assert client.get("/v1/quotes", params={"instrument_ids": ""}).status_code == 400
    indices = client.get("/v1/quotes", params={"instrument_ids": "000001.SH,HSI.HK,IXIC.US,SPX.US"})
    assert indices.status_code == 200
    assert [item["instrument_id"] for item in indices.json()["items"]] == ["000001.SH", "HSI.HK", "IXIC.US", "SPX.US"]
    overview = client.get("/v1/market-overview")
    assert overview.status_code == 200
    assert len(overview.json()["indices"]) == 8
    assert {item["market"] for item in overview.json()["markets"]} == {"A", "HK", "US"}


def test_token_auth_header_query_and_health(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, "secret"), db=db, enable_background=False)
    with TestClient(app) as client:
        assert client.get("/v1/health").status_code == 200
        denied = client.get("/v1/instruments")
        assert denied.status_code == 401
        assert denied.json()["error"] == "unauthorized"
        assert client.get("/v1/instruments", headers={"X-Api-Token": "secret"}).status_code == 200
        assert client.get("/v1/server-info", params={"token": "secret"}).status_code == 200


def test_empty_database_loads_seed_and_openapi_has_all_paths(tmp_path: Path) -> None:
    database = Database(tmp_path / "empty.db")
    app = create_app(settings_for(tmp_path), db=database, enable_background=False)
    with TestClient(app) as client:
        assert len(client.get("/v1/watchlist").json()["items"]) == 7
        schema = client.get("/openapi.json").json()
        assert set(schema["paths"]) == {
            "/", "/v1/health", "/v1/market-status", "/v1/market-overview", "/v1/instruments", "/v1/instruments/{instrument_id}",
            "/v1/watchlist", "/v1/watchlist/import", "/v1/watchlist/items", "/v1/watchlist/items/{instrument_id}",
            "/v1/watchlist/quotes", "/v1/quotes", "/v1/quotes/sparklines", "/v1/quotes/{instrument_id}/history",
            "/v1/server-info", "/v1/diagnostics", "/v1/news", "/v1/news/{news_id}",
            "/v1/market-mood", "/v1/signal-stats", "/v1/news/alerts", "/v1/digest",
        }
        assert schema["info"]["version"] == __version__
        diagnostics = schema["paths"]["/v1/diagnostics"]["get"]["responses"]
        assert diagnostics["200"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Diagnostics"}
        assert diagnostics["401"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Error"}
