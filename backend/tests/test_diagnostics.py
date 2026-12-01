from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from stocknews_scoring import openai_usage

from app import __version__
from app.db import Database
from app.main import create_app
from app.timeutil import isoformat, utc_now
from conftest import settings_for

DIAGNOSTICS_PATH = "/v1/diagnostics"
FIXTURE_TOKEN = "fixture-diagnostics-auth-value"


def test_diagnostics_requires_valid_token(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, FIXTURE_TOKEN), db=db, enable_background=False)
    with TestClient(app) as client:
        assert client.get(DIAGNOSTICS_PATH).status_code == 401
        assert client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": "incorrect"}).status_code == 401
        assert client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": FIXTURE_TOKEN}).status_code == 200
        assert client.get(DIAGNOSTICS_PATH, params={"token": FIXTURE_TOKEN}).status_code == 200


def test_diagnostics_requires_configured_token_at_root_and_when_mounted(db: Database, tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path), db=db, enable_background=False)
    parent = FastAPI()
    parent.mount("/api", app)
    with TestClient(app) as client:
        assert client.get(DIAGNOSTICS_PATH).status_code == 401
        assert client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": FIXTURE_TOKEN}).status_code == 401
    with TestClient(parent) as client:
        assert client.get(f"/api{DIAGNOSTICS_PATH}").status_code == 401


def test_diagnostics_reports_runtime_status_and_redacts_secrets(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_key = "fixture-model-access-value"
    base_url = "https://gateway.example.invalid/v1?credential=fixture-gateway-value"
    monkeypatch.setenv("OPENAI_API_KEY", api_key)
    monkeypatch.setenv("OPENAI_BASE_URL", base_url)
    monkeypatch.setenv("OPENAI_MODEL", "fixture/model")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "12.50")
    monkeypatch.setattr(openai_usage, "month_spend_usd", lambda: 1.25)
    clock = [100.0]
    monkeypatch.setattr("app.main.monotonic", lambda: clock[0])
    settings = replace(
        settings_for(tmp_path, FIXTURE_TOKEN), scorer="openai", enable_cn_flash_feeds=False,
        enable_community_feeds=False, disabled_news_sources=frozenset({"cnbc_top", "cls"}),
        disabled_quote_providers=frozenset({"yahoo", "sina_quotes"}),
    )
    db.set_meta("scorer_openai_cooldown_until", isoformat(utc_now() + timedelta(minutes=5)))
    db.record_source_success("fixture_feed")
    db.record_source_error("fixture_feed", retry_after=120)
    now = isoformat(utc_now())
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO news (id,title,title_norm,source_name,source_type,published_at,created_at,scored_at,row_valid)
            VALUES (?, ?, ?, 'fixture_feed', 'news', ?, ?, ?, ?)""",
            [(name, name, name, now, now, scored_at, valid) for name, scored_at, valid in (
                ("scored", now, 1), ("pending", None, 1), ("legacy", None, None), ("invalid", None, 0),
            )],
        )
        conn.execute("UPDATE source_health SET last_error=? WHERE name='fixture_feed'", (base_url,))
    assert db.add_watchlist("000001.SZ")
    app = create_app(settings, db=db, enable_background=False)
    clock[0] = 110.0
    with TestClient(app) as client:
        clock[0] = 152.5
        response = client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": FIXTURE_TOKEN})

    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"version", "uptime_seconds", "scorer", "sources", "storage", "token_configured"}
    assert data["version"] == __version__
    assert data["uptime_seconds"] == 42
    assert data["token_configured"] is True
    scorer = data["scorer"]
    remaining = scorer.pop("cooldown_remaining_seconds")
    assert isinstance(remaining, int) and 0 < remaining <= 300
    assert scorer == {
        "preferred_provider": "openai", "active_provider": "codex", "model": "fixture/model",
        "api_key_configured": True, "base_url_configured": True,
        "monthly_usage_usd": 1.25, "monthly_budget_usd": 12.5,
    }
    sources = data["sources"]
    assert "CNBC Technology" in sources.pop("enabled_news_sources")
    assert sources.pop("custom_rss_feeds") == []
    health = sources.pop("health")["fixture_feed"]
    assert sources == {
        "enable_cn_flash_feeds": False, "enable_global_rss_feeds": True, "enable_community_feeds": False,
        "disabled_news_sources": ["cls", "cnbc_top"], "disabled_quote_providers": ["sina_quotes", "yahoo"],
    }
    assert set(health) == {"last_success_at", "error_count", "consecutive_failures", "cooldown_until", "status"}
    assert health["last_success_at"].endswith("Z")
    assert health["cooldown_until"].endswith("Z")
    assert health["error_count"] == health["consecutive_failures"] == 1
    assert health["status"] == "cooling"
    assert data["storage"] == {
        "db_size_bytes": db.path.stat().st_size, "news_count": 4, "unscored_news_count": 2, "watchlist_count": 8,
        "wal_size_bytes": 0, "shm_size_bytes": 0,
    }
    for value in (api_key, FIXTURE_TOKEN, base_url, "fixture-gateway-value", str(tmp_path)):
        assert value not in response.text


def test_storage_stats_tracks_live_sidecars_and_installs_backlog_index(db: Database) -> None:
    with db.connect() as writer:
        writer.execute("INSERT INTO meta (key,value) VALUES ('wal_test','active')")
        writer.commit()
        stats = db.storage_stats()
        for sidecar in ("wal", "shm"):
            size = Path(f"{db.path}-{sidecar}").stat().st_size
            assert stats[f"{sidecar}_size_bytes"] == size > 0
        writer.execute("DROP INDEX idx_news_unscored_valid")

    db.init()
    with db.connect() as conn:
        assert "idx_news_unscored_valid" in {row["name"] for row in conn.execute("PRAGMA index_list(news)")}
    stats = db.storage_stats()
    assert stats["wal_size_bytes"] == stats["shm_size_bytes"] == 0


@pytest.mark.parametrize("base_url", [None, "", "  "])
def test_diagnostics_heuristic_mode_has_no_llm_usage(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str | None,
) -> None:
    if base_url is None:
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("OPENAI_BASE_URL", base_url)
    settings = replace(settings_for(tmp_path, FIXTURE_TOKEN), enable_global_rss_feeds=False)
    app = create_app(settings, db=db, enable_background=False)
    with TestClient(app) as client:
        response = client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": FIXTURE_TOKEN})

    assert response.status_code == 200
    data = response.json()
    assert data["scorer"] == {
        "preferred_provider": "heuristic", "active_provider": "heuristic", "model": None,
        "api_key_configured": False, "base_url_configured": False, "cooldown_remaining_seconds": 0,
        "monthly_usage_usd": None, "monthly_budget_usd": None,
    }
    assert "财联社电报" in data["sources"].pop("enabled_news_sources")
    assert data["sources"].pop("custom_rss_feeds") == []
    assert data["sources"] == {
        "enable_cn_flash_feeds": True, "enable_global_rss_feeds": False, "enable_community_feeds": True,
        "disabled_news_sources": [], "disabled_quote_providers": [], "health": {},
    }


def test_diagnostics_reports_unavailable_ledger_as_null(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable_ledger() -> float:
        raise openai_usage.BudgetExceeded("ledger unavailable")

    monkeypatch.setattr(openai_usage, "month_spend_usd", unavailable_ledger)
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "0")
    settings = replace(settings_for(tmp_path, FIXTURE_TOKEN), scorer="openai")
    app = create_app(settings, db=db, enable_background=False)
    with TestClient(app) as client:
        response = client.get(DIAGNOSTICS_PATH, headers={"X-Api-Token": FIXTURE_TOKEN})

    assert response.status_code == 200
    assert response.json()["scorer"]["monthly_usage_usd"] is None
    assert response.json()["scorer"]["monthly_budget_usd"] == 0.0
