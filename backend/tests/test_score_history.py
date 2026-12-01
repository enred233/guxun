from dataclasses import replace
from datetime import timedelta

from stocknews_scoring import RawNews, Scorer

from app.db import Database
from app.news_store import NewsStore
from app.timeutil import isoformat, utc_now


def test_recompute_and_purge_preserve_point_in_time_scores(db, monkeypatch):
    now = utc_now()
    item = RawNews("history", "英伟达发布财报", "", "Reuters", now)
    store = NewsStore(db)
    store.add_many([item])
    original, = Scorer(llm="heuristic").score_batch([item])
    assert store.save_score(original)

    later = now + timedelta(minutes=5)
    monkeypatch.setattr("app.news_store.utc_now", lambda: later)
    assert store.save_score(replace(original, model_version="changed-test-version", impact_score=29))
    assert store.serialize(store.get_news(item.id))["scored_at"] == isoformat(later)

    monkeypatch.setattr("app.news_store.utc_now", lambda: now + timedelta(days=8))
    store.purge()
    assert store.get_news(item.id) is None
    with db.connect() as conn:
        snapshots = conn.execute(
            "SELECT model_version,impact_score FROM news_score_history WHERE news_id=? ORDER BY scored_at",
            (item.id,),
        ).fetchall()
    assert [tuple(row) for row in snapshots] == [(original.model_version, original.impact_score), ("changed-test-version", 29)]


def test_existing_score_and_source_time_backfill_idempotently(db):
    now = utc_now()
    item = RawNews("legacy", "英伟达发布财报", "", "Reuters", now)
    store = NewsStore(db)
    store.add_many([item])
    result, = Scorer(llm="heuristic").score_batch([item])
    assert store.save_score(result)
    with db.connect() as conn:
        conn.execute("DROP TRIGGER news_score_history_insert")
        conn.execute("DROP TRIGGER news_score_history_update")
        conn.execute("DROP TABLE news_score_history")
        conn.execute("DELETE FROM meta WHERE key='news_score_history_r3'")
        conn.execute("UPDATE news SET reaction_at=?,model_version=NULL WHERE id=?", (isoformat(now), item.id))
    db.set_meta("source_success:old_feed", isoformat(now))

    Database(db.path)
    migrated = Database(db.path)
    with migrated.connect() as conn:
        snapshot, = conn.execute("SELECT news_id,model_version,reaction_at FROM news_score_history").fetchall()
    assert tuple(snapshot) == (item.id, "legacy-unknown", isoformat(now))
    assert migrated.source_health()["old_feed"] == {"last_success_at": isoformat(now), "error_count": 0,
        "consecutive_failures": 0, "last_error": None, "cooldown_until": None, "status": "ok"}
