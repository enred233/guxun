from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from unittest.mock import Mock

from fastapi.testclient import TestClient
from stocknews_scoring import RawNews, Scorer, llm_cli

from app import news_store
from app.main import create_app
from app.news_store import NewsStore
from app.pipeline import IngestionService
from app.timeutil import utc_now
from conftest import settings_for


def seed_old(db, count=1):
    now = utc_now()
    old_ids = [f"old-{index}" for index in range(count)]
    items = [
        RawNews(news_id, sha256(news_id.encode()).hexdigest(), "", "Reuters", now - timedelta(minutes=index + 1))
        for index, news_id in enumerate([*old_ids, "current", "pending", "expired"])
    ]
    items[-1] = replace(items[-1], published_at=now - timedelta(hours=49))
    store = NewsStore(db)
    store.add_many(items)
    for result in Scorer(llm="heuristic").score_batch(items):
        if result.news_id == "pending":
            continue
        if result.news_id != "current":
            result = replace(result, model_version="kimi-k3.1-pro/prompt-v2", impact_score=99)
        store.save_score(result)
    return store


def test_heuristic_stale_rescore_refreshes_only_recent_old_version(db, tmp_path):
    store = seed_old(db, 25)
    service = IngestionService(db, Mock(), settings_for(tmp_path))
    assert store.rescore_count() == 25
    assert service.rescore_stale() == 25
    assert store.rescore_count() == 0
    assert store.get_news("old-0")["model_version"] == "heuristic-v3"
    assert store.get_news("old-0")["impact_score"] < 99
    assert store.get_news("expired")["impact_score"] == 99
    assert store.get_news("current")["model_version"] == "heuristic-v3"
    assert store.get_news("pending") is None
    assert service.rescore_stale() == 0


def test_llm_stale_rescore_claims_at_most_one_batch_per_interval(db, tmp_path, monkeypatch):
    store = seed_old(db, 13)
    settings = replace(settings_for(tmp_path), scorer="kimi")
    calls = Mock(return_value="[]")
    monkeypatch.setattr(llm_cli, "run_llm", calls)
    assert IngestionService(db, Mock(), settings).rescore_stale() == 12
    assert IngestionService(db, Mock(), settings).rescore_stale() == 0
    assert calls.call_count == 1
    assert len(store.stale()) == 1


def test_llm_rescore_queue_progresses_with_fresh_news_backlog(db, tmp_path, monkeypatch):
    store = seed_old(db, 13)
    settings = replace(settings_for(tmp_path, "test-token"), scorer="kimi")
    app = create_app(settings, db=db, enable_background=False)
    service = app.state.ingestion
    clock = utc_now()
    monkeypatch.setattr(news_store, "utc_now", lambda: clock)
    monkeypatch.setattr(service, "translate_pending", Mock())
    calls = Mock(return_value="[]")
    monkeypatch.setattr(llm_cli, "run_llm", calls)

    fresh = [
        RawNews(f"fresh-{i}", sha256(f"fresh-{i}".encode()).hexdigest(), "", "Reuters", clock)
        for i in range(25)
    ]
    store.add_many(fresh)

    with TestClient(app, headers={"X-Api-Token": "test-token"}) as client:
        assert client.get("/v1/server-info").json()["rescore_queue_length"] == 13
        service.process_scores()
        assert store.unscored(1)
        assert calls.call_count == 3  # Two fresh batches and one stale batch.
        assert client.get("/v1/server-info").json()["rescore_queue_length"] == 1

        service.process_scores()
        assert calls.call_count == 4  # Only the remaining fresh items.
        assert client.get("/v1/server-info").json()["rescore_queue_length"] == 1

        clock += timedelta(seconds=settings.rescore_llm_interval_sec)
        service.process_scores()
        assert calls.call_count == 5
        assert client.get("/v1/server-info").json()["rescore_queue_length"] == 0


def test_server_info_exposes_active_scorer(db, tmp_path, monkeypatch):
    settings = replace(settings_for(tmp_path, "test-token"), scorer="kimi")
    app = create_app(settings, db=db, enable_background=False)

    def run(provider, prompt, timeout):
        if provider == "kimi":
            raise llm_cli.QuotaError("429")
        return "[]"

    monkeypatch.setattr(llm_cli, "run_llm", run)
    with TestClient(app, headers={"X-Api-Token": "test-token"}) as client:
        initial = client.get("/v1/server-info").json()
        assert initial["scorer"] == "kimi"
        assert initial["scorer_cooldown_seconds"] == 0
        app.state.news.add_many([RawNews("new", "腾讯发布业绩指引", "", "Reuters", utc_now())])
        assert app.state.ingestion.score_pending() == 1
        fallback = client.get("/v1/server-info").json()
        assert fallback["scorer"] == "codex"
        assert 0 < fallback["scorer_cooldown_seconds"] <= settings.scorer_cooldown_minutes * 60


def test_score_write_checks_for_input_changed_by_collection(db):
    store = NewsStore(db)
    store.add_many([RawNews("earnings", "英伟达发布财报", "", "Reuters", utc_now())])
    item, = store.unscored()
    result, = Scorer(llm="heuristic").score_batch([item])
    with db.connect() as conn:
        conn.execute("UPDATE news SET summary=? WHERE id=?", ("净利润增长30%", item.id))
    assert not store.save_score(result, source_item=item)
    assert [row.id for row in store.unscored()] == [item.id]


def test_openai_rescore_stops_when_backlog_budget_hit(db, tmp_path, monkeypatch):
    from stocknews_scoring import openai_usage

    store = seed_old(db, 13)
    settings = replace(settings_for(tmp_path), scorer="openai")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    monkeypatch.setenv("OPENAI_RESCORE_MONTHLY_BUDGET_USD", "15")
    calls = Mock(return_value="[]")
    monkeypatch.setattr(llm_cli, "run_llm", calls)

    def refuse(*args, **kwargs):
        raise openai_usage.BudgetExceeded("OpenAI rescore spend guard reached")

    monkeypatch.setattr(openai_usage, "ensure_rescore_budget", refuse)
    assert IngestionService(db, Mock(), settings).rescore_stale() == 0
    assert calls.call_count == 0
    assert store.rescore_count() == 13
