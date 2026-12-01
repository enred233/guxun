from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from stocknews_scoring import InstrumentRef, RawNews, Scorer

from app import news_store
from app.db import Database
from app.timeutil import isoformat


START = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def article(store, key, ref="600519.SH", title=None, official=False):
    item = RawNews(key, title or sha256(key.encode()).hexdigest(), "", "公告" if official else "媒体",
                   START - timedelta(days=1), source_type="official" if official else "media")
    store.add_many([item])
    result, = Scorer(llm="heuristic").score_batch([item])
    return replace(result, instruments=[InstrumentRef(ref, 1)] if ref else [])


def page(client, since=START, **params):
    result = client.get("/v1/news/alerts", params={"since": isoformat(since), **params})
    assert result.status_code == 200
    return result.json()


def ids(response):
    return [item["id"] for item in response["items"]]


def test_since_insertion_or_upcross_including_reactions(client, monkeypatch):
    store = client.app.state.news
    clock = START - timedelta(minutes=5)
    monkeypatch.setattr(news_store, "utc_now", lambda: clock)
    low = article(store, "low")
    existing = article(store, "existing")
    fall = article(store, "fall")
    store.save_score(replace(low, impact_score=72))
    store.save_score(replace(existing, impact_score=78))
    store.save_score(replace(fall, impact_score=61))
    clock = START
    store.save_score(replace(low, impact_score=75))
    assert ids(page(client)) == []  # since is exclusive
    clock += timedelta(microseconds=1)
    store.save_score(replace(low, impact_score=74))
    with store.db.connect() as conn:
        store.save_reaction(conn, replace(low, impact_score=76), isoformat(clock), clock)
    store.save_score(replace(existing, impact_score=83))
    store.save_score(replace(fall, impact_score=90))
    clock += timedelta(minutes=1)
    store.save_score(replace(fall, impact_score=60))
    store.save_score(replace(article(store, "outside", ref=None), impact_score=85))
    clock += timedelta(minutes=1)
    store.save_score(replace(article(store, "new"), impact_score=80))
    assert ids(page(client)) == ["low", "new"]
    assert [row["alert_reason"] for row in page(client)["items"]] == ["score_up", "new"]
    assert ids(page(client, watchlist_only=False)) == ["low", "outside", "new"]
    assert ids(page(client, min_impact=80)) == ["existing", "new"]
    assert client.get("/v1/news/alerts", params={"since": "2026-11-24"}).status_code == 422
    assert client.get("/v1/news/alerts", params={"since": isoformat(START), "min_impact": 101}).status_code == 422


def test_alerts_keep_cluster_trigger_when_primary_is_replaced(client, monkeypatch):
    store = client.app.state.news
    clock = START - timedelta(minutes=1)
    monkeypatch.setattr(news_store, "utc_now", lambda: clock)
    title = "甲公司正式披露海外生产项目进展"
    store.save_score(replace(article(store, "early", title=title), impact_score=80))
    clock += timedelta(minutes=2)
    store.save_score(replace(article(store, "confirmed", title=title, official=True), impact_score=81))
    assert ids(page(client)) == []
    assert ids(page(client, START - timedelta(minutes=2))) == ["confirmed"]
    assert ids(page(client, min_impact=81)) == ["confirmed"]


def test_alert_burst_pages_in_order_under_equal_timestamps(client, monkeypatch):
    store = client.app.state.news
    monkeypatch.setattr(news_store, "utc_now", lambda: START + timedelta(seconds=1))
    for number in range(23):
        store.save_score(replace(article(store, f"news-{number:02d}"), impact_score=80))
    first = page(client)
    assert ids(first) == [f"news-{i:02d}" for i in range(20)]
    second = page(client, cursor=first["next_cursor"])
    assert ids(second) == ["news-20", "news-21", "news-22"] and second["next_cursor"] is None
    assert client.get("/v1/news/alerts", params={"since": isoformat(START), "cursor": "bad"}).status_code == 400


def test_old_db_backfill_preserves_crossing_time_and_is_idempotent(client, db, monkeypatch):
    store = client.app.state.news
    clock = START - timedelta(minutes=1)
    monkeypatch.setattr(news_store, "utc_now", lambda: clock)
    result = article(store, "upgrade")
    store.save_score(replace(result, impact_score=65))
    clock = START + timedelta(minutes=1)
    store.save_score(replace(result, impact_score=78))
    clock += timedelta(minutes=1)
    with store.db.connect() as conn:
        store.save_reaction(conn, replace(result, impact_score=79), isoformat(START + timedelta(minutes=1)), clock)
    with db.connect() as conn:
        conn.execute("DELETE FROM news_impact_changes")
        conn.execute("DELETE FROM meta WHERE key='news_impact_changes_r8'")
    for _ in range(2):
        Database(db.path)
        assert ids(page(client)) == ["upgrade"]
        assert ids(page(client, START + timedelta(minutes=1))) == []
        with db.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM news_impact_changes").fetchone()[0] == 3
