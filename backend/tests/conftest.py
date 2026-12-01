from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

backend_dir = Path(__file__).resolve().parents[1]
# A worktree may share its venv with main. Exercise this checkout's scorer.
sys.path[:0] = [str(backend_dir), str(backend_dir.parent / "scoring")]

from app.config import Settings
from app.db import Database
from app.instruments import COMMON_ALIASES, DEFAULT_WATCHLIST, seed_watchlist

# Importing main constructs its default ASGI application before fixtures run.
_bootstrap = TemporaryDirectory(prefix="stocknews-pytest-")
with patch.dict("os.environ", DB_PATH=str(Path(_bootstrap.name) / "bootstrap.db")):
    from app.main import create_app


def instrument(instrument_id: str, name: str, market: str, exchange: str, currency: str, connect: bool | None = None) -> dict:
    return {
        "id": instrument_id, "symbol": instrument_id.split(".")[0], "market": market,
        "exchange": exchange, "name_zh": name, "name_en": None, "currency": currency,
        "tradable_for_mainland": True, "hk_stock_connect": connect,
        "aliases": COMMON_ALIASES.get(instrument_id, []), "updated_at": "2026-11-24T00:00:00Z",
    }


@pytest.fixture(autouse=True)
def _clear_openai_api_key(monkeypatch):
    # Tests must never inherit a real key from the process or user environment,
    # and must never block on the shared process-wide OpenAI rate limiter.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from stocknews_scoring import openai_usage
    monkeypatch.setattr(openai_usage.limiter, "wait", lambda: None)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    items = [
        instrument("600519.SH", "贵州茅台", "A", "SSE", "CNY"),
        instrument("300750.SZ", "宁德时代", "A", "SZSE", "CNY"),
        instrument("000001.SZ", "平安银行", "A", "SZSE", "CNY"),
        instrument("00700.HK", "腾讯控股", "HK", "HKEX", "HKD", True),
        instrument("09988.HK", "阿里巴巴-W", "HK", "HKEX", "HKD", True),
        instrument("NVDA.US", "英伟达", "US", "NASDAQ", "USD"),
        instrument("AAPL.US", "苹果", "US", "NASDAQ", "USD"),
        instrument("TSLA.US", "特斯拉", "US", "NASDAQ", "USD"),
    ]
    database.upsert_instruments(items)
    seed_watchlist(database)
    return database


def settings_for(tmp_path: Path, token: str = "") -> Settings:
    return Settings(
        db_path=tmp_path / "test.db", api_token=token, scorer="heuristic",
        ingest_interval_sec=180, finnhub_api_key="", public_url_file=tmp_path / "public_url.txt",
    )


@pytest.fixture
def client(db: Database, tmp_path: Path):
    app = create_app(settings_for(tmp_path), db=db, enable_background=False)
    with TestClient(app) as test_client:
        yield test_client
