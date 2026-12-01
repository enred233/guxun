import json
from datetime import date, datetime

import httpx
import pytest
from stocknews_scoring.daily_prices import SQLiteDailyPrices

from app.daily_closes import DailyCloseCollector, _daily_bars, market_sessions
from app.event_study import run_study


def test_collects_watchlist_and_recent_news_after_local_close(db, monkeypatch):
    with db.connect() as conn:
        conn.execute("DELETE FROM watchlist")
        conn.execute("INSERT INTO watchlist VALUES ('600519.SH','2026-11-24T00:00:00Z')")
        conn.execute(
            """INSERT INTO news(id,title,title_norm,source_name,source_type,published_at,created_at,
                                instrument_hints_json)
            VALUES('fresh','宁德时代公告','宁德时代公告','测试','media','2026-11-25T00:00:00Z',
                   '2026-11-25T00:00:00Z','["300750.SZ"]')"""
        )
    collection = DailyCloseCollector(db)
    requests = []

    def daily_bars(client, instrument, start, end, attempt):
        requests.append((instrument["id"], end))
        return {"2026-11-24": 19, "2026-11-25": 20, "2026-11-26": 21}

    monkeypatch.setattr("app.daily_closes._daily_bars", daily_bars)
    assert collection.run_market("A", now=datetime.fromisoformat("2026-11-25T07:34:59Z")) == 3
    assert {day for _, day in requests} == {date(2026, 11, 24)}
    requests.clear()
    assert collection.run_market("A", now=datetime.fromisoformat("2026-11-25T07:35:00Z")) == 3
    assert requests == [
        ("300750.SZ", date(2026, 11, 25)), ("600519.SH", date(2026, 11, 25)),
        ("CSI300", date(2026, 11, 25)),
    ]
    assert collection.run_market("A", now=datetime.fromisoformat("2026-11-25T08:00:00Z")) == 0
    bars, source = SQLiteDailyPrices(db.path).closes("300750.SZ", "A", date(2026, 11, 24), date(2026, 11, 27))
    assert bars == {"2026-11-24": 19, "2026-11-25": 20}
    assert source == "tencent_daily_closes"


def test_source_retries_and_circuit_blocks_repeated_outages(db, monkeypatch):
    collection = DailyCloseCollector(db)
    failures = []

    def provider_outage(client, instrument, start, end, attempt):
        failures.append((instrument["id"], attempt))
        raise httpx.ConnectError("provider unavailable")

    monkeypatch.setattr("app.daily_closes._daily_bars", provider_outage)
    monkeypatch.setattr("app.daily_closes.time.sleep", lambda seconds: None)
    now = datetime.fromisoformat("2026-11-25T08:00:00Z")
    assert collection.run_market("A", now=now) == 0
    assert [attempt for _, attempt in failures] == [0, 1, 0, 1, 0]
    assert collection.run_market("HK", now=now) == 0
    assert len(failures) == 5
    with db.connect() as conn:
        health = conn.execute("SELECT error_count, last_success_at FROM source_health WHERE name=?",
                              ("tencent_daily_closes",)).fetchone()
    assert tuple(health) == (5, None)


def test_missing_session_is_retried_without_recording_an_outage(db, monkeypatch):
    collection = DailyCloseCollector(db)
    attempts = []
    monkeypatch.setattr("app.daily_closes._daily_bars",
                        lambda client, item, start, end, attempt: attempts.append(item["id"]) or {})
    now = datetime.fromisoformat("2026-11-25T10:00:00Z")
    for _ in range(4):
        assert collection.run_market("HK", now=now) == 0
    assert attempts.count("HSI") == 3
    assert db.source_health()["tencent_daily_closes"]["status"] == "ok"
    assert db.source_health()["tencent_daily_closes"]["error_count"] == 0


def test_yahoo_parser_reads_actual_close_on_market_date():
    bar = datetime.fromisoformat("2026-11-24T14:30Z")
    payload = {"chart": {"result": [{"timestamp": [bar.timestamp()], "indicators": {
        "quote": [{"close": [42]}], "adjclose": [{"adjclose": [40]}],
    }}]}}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as client:
        result = _daily_bars(client, {"id": "QQQ.US", "market": "US", "yahoo_code": "QQQ"},
                             date(2026, 11, 24), date(2026, 11, 24), 0)
    assert result == {"2026-11-24": 42}


def test_market_calendars_keep_holidays_and_early_closes():
    us = market_sessions("US", date(2026, 11, 25), date(2026, 11, 27))
    assert [(stamp.day, stamp.hour) for stamp in us] == [(25, 16), (27, 13)]
    hk = market_sessions("HK", date(2026, 12, 24), date(2026, 12, 25))
    assert [(stamp.day, stamp.hour) for stamp in hk] == [(24, 12)]
    cross_year = market_sessions("A", date(2026, 12, 31), date(2027, 1, 5), a_trade_dates={date(2027, 1, 5)})
    assert [stamp.date() for stamp in cross_year] == [date(2026, 12, 31), date(2027, 1, 5)]


def test_study_uses_archived_first_score_and_stored_bars(db):
    collection = DailyCloseCollector(db)
    reference = json.dumps([{"instrument_id": "NVDA.US", "relevance": 0.95}])
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO news_score_history
            (news_id,scored_at,model_version,published_at,title,summary,source_name,signal,instruments_json,impact_score)
            VALUES ('archived', ?, ?, '2026-11-24T17:00:00Z','Nvidia earnings release','','测试',?,?,60)""",
            [("2026-11-24T21:05:00Z", "heuristic-v3", "利好", reference),
             ("2026-11-24T22:00:00Z", "kimi-v3", "利空", reference)],
        )
    now = datetime.fromisoformat("2026-11-27T22:00:00Z")
    for ticker, close in (("NVDA", 106), ("SPY", 101), ("QQQ", 102)):
        collection._save({"id": f"{ticker}.US", "market": "US", "currency": "USD"},
                         {"2026-11-25": 100, "2026-11-27": close}, date(2026, 11, 27), "fixture", now)
    report = run_study(db.path, now)
    assert report["score_selection"] == "first_recorded_score"
    assert report["stored_score_versions"] == {"heuristic-v3": 1}
    assert report["publication"]["planning_exclusions"] == {"score_unavailable_before_publication_entry": 1}
    event, = report["score_ready"]["results"]
    assert event["entry_date"] == "2026-11-25"
    assert event["signal"] == "利好"
    assert event["horizons"]["1"]["excess_return_pct"] == pytest.approx(5)
    assert report["price_coverage"]["SPY"]["valid_closes"] == 2
