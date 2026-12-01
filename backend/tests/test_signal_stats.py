import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from stocknews_scoring import InstrumentRef, RawNews, Scorer

from app.daily_closes import DailyCloseCollector
from app.news_store import NewsStore
from app.signal_stats import signal_stats


FRIDAY = "2026-11-20T04:00:00Z"
MONDAY = datetime(2026, 11, 23, 8, tzinfo=timezone.utc)


def snapshot(db, key, *, when=FRIDAY, scored=None, signal="利好", impact=70, primary="600519.SH", kind="earnings"):
    refs = [{"instrument_id": "AAPL.US", "relevance": 0.4}, {"instrument_id": primary, "relevance": 0.9}]
    with db.connect() as conn:
        conn.execute("""INSERT INTO news_score_history(news_id,published_at,scored_at,model_version,title,
            summary,source_name,signal,impact_score,instruments_json,event_type) VALUES(?,?,?,'test','','','',?,?,?,?)""",
                     (key, when, scored or when, signal, impact, json.dumps(refs), kind))


def closes(db, instrument, market, bars):
    DailyCloseCollector(db)
    with db.connect() as conn:
        conn.executemany("""INSERT INTO daily_closes(instrument_id,trade_date,market,close,currency,source,fetched_at)
               VALUES(?,?,?,?,'CNY','test',?)""", [(instrument, day, market, value, FRIDAY) for day, value in bars])


def test_empty_stats_and_invalid_threshold(client):
    empty = {"samples": 0, "hit_rate": None, "avg_next_day_pct": None}
    assert client.get("/v1/signal-stats").json() == {
        "overall": empty, "by_market": dict.fromkeys(("A", "HK", "US"), empty), "last_30d": empty,
    }
    assert client.get("/v1/signal-stats?min_impact=101").status_code == 422


def test_first_scores_primary_market_and_twenty_sample_boundary(db):
    closes(db, "600519.SH", "A", [("2026-11-20", 100), ("2026-11-23", 110)])
    closes(db, "00700.HK", "HK", [("2026-09-21", 100), ("2026-09-22", 90)])
    snapshot(db, "hongkong", when="2026-09-21T02:00:00Z", primary="00700.HK", signal="利空", impact=80)
    for i in range(19):
        snapshot(db, str(i), signal="利空" if i < 4 else "利好")
    snapshot(db, "0", scored="2026-11-21T00:00:00Z", signal="利好", impact=99)
    snapshot(db, "late", scored="2026-11-20T07:01:00Z")
    snapshot(db, "watch", signal="观望")
    snapshot(db, "low", impact=69)
    stats = signal_stats(db, 70, MONDAY)
    assert stats["overall"] == {"samples": 20, "hit_rate": .8, "avg_next_day_pct": pytest.approx(9)}
    assert stats["by_market"]["A"] == stats["last_30d"] == {
        "samples": 19, "hit_rate": None, "avg_next_day_pct": pytest.approx(10)}
    assert stats["by_market"]["HK"]["samples"] == 1
    assert signal_stats(db, 75, MONDAY)["overall"]["samples"] == 1


def test_missing_or_unfinished_next_session_cannot_be_skipped(db):
    closes(db, "600519.SH", "A", [("2026-11-20", 100), ("2026-11-24", 120)])
    closes(db, "NVDA.US", "US", [("2026-11-25", 100), ("2026-11-27", 85)])
    snapshot(db, "missing-monday")
    snapshot(db, "holiday", primary="NVDA.US", when="2026-11-25T15:30:00Z", signal="利空")
    before = datetime(2026, 11, 27, 17, 59, tzinfo=timezone.utc)
    assert signal_stats(db, 70, before)["overall"]["samples"] == 0
    after = before.replace(hour=18)
    stats = signal_stats(db, 70, after)
    assert stats["overall"]["samples"] == 1
    assert stats["by_market"]["US"]["avg_next_day_pct"] == pytest.approx(-15)


def test_cluster_representative_change_counts_once_after_purge(db):
    store = NewsStore(db)
    stamp = datetime.fromisoformat(FRIDAY)
    title = "某科技企业公开披露最新一轮芯片生产计划"
    store.add_many([RawNews("early", title, "", "财联社电报", stamp)])
    snapshot(db, "early")
    store.add_many([RawNews("official", title, "", "交易所公告", stamp, source_type="official")])
    with db.connect() as conn:
        assert conn.execute("SELECT id FROM news").fetchall()[0][0] == "official"
        conn.execute("DELETE FROM news")
    snapshot(db, "official", scored="2026-11-20T05:00:00Z", signal="利空")
    closes(db, "600519.SH", "A", [("2026-11-20", 100), ("2026-11-23", 110)])
    assert signal_stats(db, 70, MONDAY)["overall"]["samples"] == 1


def test_news_track_record_uses_only_completed_prior_peers(client, db, monkeypatch):
    monkeypatch.setattr("app.signal_stats.utc_now", lambda: MONDAY)
    monkeypatch.setattr("app.news_store.utc_now", lambda: MONDAY)
    for i in range(20):
        snapshot(db, f"past-{i}")
    snapshot(db, "other-type", kind="macro")
    snapshot(db, "opposite", signal="利空")
    snapshot(db, "other-market", primary="00700.HK")
    closes(db, "600519.SH", "A", [("2026-11-20", 100), ("2026-11-23", 105)])
    closes(db, "00700.HK", "HK", [("2026-11-20", 100), ("2026-11-23", 100)])
    store = client.app.state.news
    for key, when, kind in [("before", FRIDAY, "earnings"), ("after", MONDAY.isoformat(), "earnings"),
                            ("sparse", MONDAY.isoformat(), "macro")]:
        raw = RawNews(key, key, "", "媒体", datetime.fromisoformat(when))
        store.add_many([raw])
        result, = Scorer(llm="heuristic").score_batch([raw])
        store.save_score(replace(result, signal="利好", impact_score=79, event_type=kind,
                                 instruments=[InstrumentRef("600519.SH", 1)]))
    for key in ("before", "sparse"):
        assert client.get(f"/v1/news/{key}").json()["track_record"] is None
    record = {"samples": 20, "hit_rate": 1}
    assert client.get("/v1/news/after").json()["track_record"] == record
    assert next(item for item in client.get("/v1/news?hours=168").json()["items"] if item["id"] == "after")["track_record"] == record


@pytest.mark.parametrize(("field", "value"), [("instruments_json", "[1]"), ("published_at", "日期待补")])
def test_corrupt_score_history_does_not_break_news_list(client, db, caplog, field, value):
    from claim_cases import article

    snapshot(db, "broken-history")
    closes(db, "600519.SH", "A", [("2026-11-20", 100), ("2026-11-23", 105)])
    with db.connect() as conn:
        conn.execute(f"UPDATE news_score_history SET {field}=? WHERE news_id='broken-history'", (value,))
    raw = article("healthy-story", "贵州茅台预计全年业绩大增", 1)
    store = client.app.state.news
    store.add_many([raw])
    result, = Scorer(llm="heuristic").score_batch([raw])
    store.save_score(replace(result, signal="利好", event_type="earnings", instruments=[InstrumentRef("600519.SH", 1)]))
    response = client.get("/v1/news", params={"sort": "time"})
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["items"]] == ["healthy-story"]
    assert client.get("/v1/news/healthy-story").status_code == 200
    assert "broken-history" in caplog.text
