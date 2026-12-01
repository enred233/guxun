from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import app.security as security
from app.db import Database
from app.main import create_app
from app.security import SensitiveDataFilter
from conftest import settings_for


def test_all_non_health_routes_require_token(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, "secret"), db=db, enable_background=False)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.post("/").status_code == 401
        assert client.head("/nested").status_code == 401
        for path in ("/openapi.json", "/docs", "/redoc", "/v1/server-info", "/v1/diagnostics", "/v1/news"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers={"X-Api-Token": "secret"}).status_code == 200
        health = client.get("/v1/health")
        assert health.status_code == 200
        assert set(health.json()) == {"status", "time"}


def test_httpx_feed_request_omits_arbitrary_query_values() -> None:
    url = httpx.URL("https://feeds.example/daily", params={"subscription": "fixture", "region": "east"})
    record = logging.LogRecord("httpx", logging.INFO, __file__, 1, 'HTTP Request: %s %s "%s"',
                               ("GET", url, "200 OK"), None)
    SensitiveDataFilter().filter(record)
    assert record.getMessage() == 'HTTP Request: GET https://feeds.example/daily?[redacted] "200 OK"'


def test_access_log_query_token_is_redacted() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s" %s',
        ("127.0.0.1:1234", "GET /v1/news?limit=100&token=topsecret&hours=24 HTTP/1.1", 200),
        None,
    )
    SensitiveDataFilter().filter(record)
    message = record.getMessage()
    assert "topsecret" not in message
    assert "token=***&hours=24" in message


def test_rate_limit_is_120_per_ip_per_minute(
    db: Database, tmp_path: Path, monkeypatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(security, "monotonic", lambda: clock[0])
    app = create_app(settings_for(tmp_path), db=db, enable_background=False)
    with TestClient(app) as client:
        for _ in range(120):
            assert client.get("/v1/health").status_code == 200
        limited = client.get("/v1/health")
        assert limited.status_code == 429
        assert limited.json()["error"] == "rate_limited"
        assert int(limited.headers["Retry-After"]) >= 1
        clock[0] += 61
        assert client.get("/v1/health").status_code == 200


def test_unauthorized_requests_also_count_toward_rate_limit(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, "secret"), db=db, enable_background=False)
    with TestClient(app) as client:
        for _ in range(120):
            assert client.get("/v1/server-info").status_code == 401
        assert client.get("/v1/server-info").status_code == 429


def test_request_body_limit_includes_chunked_requests(client: TestClient) -> None:
    large = b'{"instrument_id":"' + b"x" * (16 * 1024) + b'"}'
    response = client.post("/v1/watchlist/items", content=large, headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.json()["error"] == "request_too_large"

    chunked = client.post(
        "/v1/watchlist/items",
        content=iter((large[:100], large[100:])),
        headers={"Content-Type": "application/json"},
    )
    assert chunked.status_code == 413

    get_with_body = client.request("GET", "/v1/health", content=large)
    assert get_with_body.status_code == 413


def test_cors_is_opt_in_and_preflight_does_not_expose_data(db: Database, tmp_path: Path) -> None:
    origin = "https://app.example"
    headers = {"Origin": origin, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "X-Api-Token"}
    settings = settings_for(tmp_path, "secret")
    default_app = create_app(settings, db=db, enable_background=False)
    with TestClient(default_app) as client:
        response = client.get("/v1/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in response.headers
        for path, request_headers in (("/", {}), ("/v1/news", {}), ("/v1/news", headers)):
            denied = client.options(path, headers=request_headers)
            assert denied.status_code == 401
            assert denied.json()["error"] == "unauthorized"
            assert set(denied.json()) == {"error", "message"}

    settings = replace(settings, cors_origins=(origin,))
    app = create_app(settings, db=db, enable_background=False)
    with TestClient(app) as client:
        preflight = client.options("/v1/instruments", headers=headers)
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == origin
        assert preflight.text == "OK"
        for incomplete_or_disallowed in (
            {"Origin": origin}, {"Access-Control-Request-Method": "GET"}, {**headers, "Origin": "https://other.example"},
        ):
            denied = client.options("/v1/instruments", headers=incomplete_or_disallowed)
            assert denied.status_code == 401
            assert denied.json()["error"] == "unauthorized"
            assert "access-control-allow-origin" not in denied.headers
        denied = client.get("/v1/instruments", headers={"Origin": origin})
        assert denied.status_code == 401
        allowed = client.get("/v1/instruments", headers={"Origin": origin, "X-Api-Token": "secret"})
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == origin


def test_parameter_lengths_and_pagination_limits(client: TestClient) -> None:
    assert client.get("/v1/instruments", params={"q": "x" * 201}).status_code == 422
    assert client.get("/v1/instruments", params={"cursor": "1" * 11}).status_code == 422
    assert client.get("/v1/instruments", params={"limit": 101}).status_code == 422
    assert client.get("/v1/news", params={"instrument_id": "x" * 33}).status_code == 422
    assert client.get("/v1/quotes", params={"instrument_ids": "x" * 2001}).status_code == 422
    assert client.post("/v1/watchlist/items", json={"instrument_id": "x" * 33}).status_code == 422


def test_unhandled_error_is_generic(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path), db=db, enable_background=False)

    @app.get("/v1/test-error")
    def test_error() -> None:
        raise RuntimeError("sensitive database detail")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/v1/test-error")
        assert response.status_code == 500
        assert response.json() == {"error": "internal_error", "message": "服务器内部错误"}
        assert "sensitive" not in response.text
