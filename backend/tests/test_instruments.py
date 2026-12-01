from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.db import Database
from app.instruments import (
    US_CHINA, US_ETFS, US_TECH, InstrumentCatalog, _complete_hk_list, _hk_item,
    load_seed, refresh_instruments_daily,
)


def test_instrument_directory_failure_is_not_retried_same_day(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def fail(database: Database) -> InstrumentCatalog:
        nonlocal calls
        calls += 1
        raise RuntimeError("limited")

    monkeypatch.setattr("app.instruments.fetch_live_instruments", fail)
    with pytest.raises(RuntimeError, match="limited"):
        refresh_instruments_daily(db)
    assert refresh_instruments_daily(db) is None
    assert calls == 1


def test_seed_upgrades_existing_catalog_and_is_idempotent(db: Database) -> None:
    assert db.get_instrument("POWI.US") is None
    assert load_seed(db) > 0
    assert load_seed(db) == 0
    assert db.get_instruments(f"{symbol}.US" for symbol in US_TECH | US_CHINA | US_ETFS.keys()).keys() == {
        f"{symbol}.US" for symbol in US_TECH | US_CHINA | US_ETFS.keys()
    }
    assert db.get_instrument("POWI.US")["name_zh"] == "帕沃英蒂格盛"
    assert db.get_instrument("LCID.US")["exchange"] == "NASDAQ"
    assert db.get_instrument("SPY.US")["exchange"] == "NYSE Arca"
    assert all(db.get_instrument(symbol)["instrument_type"] == "etf" for symbol in ("SPY.US", "QQQ.US", "SMH.US"))
    assert db.get_instrument("688981.SH")["exchange"] == "SSE"
    assert any(item["exchange"] == "BSE" for item in db.all_instruments())
    assert db.get_instrument("00005.HK")["hk_stock_connect"] is True


def test_stock_connect_refresh_marks_removed_members_and_keeps_watchlist(db: Database, tmp_path: Path) -> None:
    removed = "00700.HK"
    fresh = _hk_item("3032", "恒生科技ETF", "TECH ETF", "etf")
    db.upsert_instruments([fresh], stock_connect_as_of="2026-11-25")

    item = db.get_instrument(removed)
    assert item and item["hk_stock_connect"] is False and item["tradable_for_mainland"] is False
    assert db.list_instruments(q=removed, market="HK")[1] == 0
    assert removed in {row["instrument_id"] for row in db.list_watchlist()}
    assert db.get_instrument("03032.HK")["hk_stock_connect"] is True

    stale_seed = tmp_path / "stale.json"
    stale_seed.write_text(json.dumps({
        "stock_connect_as_of": "2026-11-24",
        "items": [_hk_item("700", "腾讯控股", "Tencent", "equity")],
    }), encoding="utf-8")
    assert load_seed(db, stale_seed) == 0
    assert db.get_instrument(removed)["hk_stock_connect"] is False
    assert db.get_instrument("03032.HK")["hk_stock_connect"] is True


def test_partial_stock_connect_list_cannot_change_eligibility(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    only_item = _hk_item("700", "腾讯控股", "Tencent", "equity")
    monkeypatch.setattr("app.instruments._fetch_hk_from_sse", lambda: ("2026-11-24", [only_item]))
    monkeypatch.setattr("app.instruments._fetch_hk_from_szse", lambda: _complete_hk_list([only_item], 2))
    with pytest.raises(ValueError, match="Incomplete Stock Connect list"):
        refresh_instruments_daily(db)
    assert db.get_instrument("09988.HK")["hk_stock_connect"] is True
    assert db.source_health()["instruments_sse_southbound"]["last_success_at"]
    assert db.source_health()["instruments_szse_southbound"]["error_count"] == 1
