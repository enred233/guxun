from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from fastapi.testclient import TestClient
from stocknews_scoring import RawNews, llm_cli
from stocknews_scoring import scorer as scorer_module

from app import pipeline
from app.main import create_app
from app.timeutil import parse_datetime, utc_now
from conftest import settings_for


def test_kimi_quota_cooldown_survives_restart_and_expires(tmp_path, monkeypatch):
    start = utc_now()
    elapsed = 0
    calls = []

    def run(provider, prompt, timeout):
        calls.append(provider)
        if provider == "kimi" and elapsed == 0:
            raise llm_cli.QuotaError("HTTP 429")
        return "[]"

    monkeypatch.setattr(pipeline, "utc_now", lambda: start + timedelta(seconds=elapsed))
    monkeypatch.setattr(scorer_module, "monotonic", lambda: 100 + elapsed)
    monkeypatch.setattr(llm_cli, "run_llm", run)
    settings = replace(settings_for(tmp_path, "test-token"), scorer="kimi", scorer_cooldown_minutes=1)
    headers = {"X-Api-Token": "test-token"}

    def score(app, news_id, title):
        assert app.state.news.add_many([RawNews(news_id, title, "", "Reuters", utc_now())]) == (1, 0)
        assert app.state.ingestion.score_pending() == 1

    def assert_status(client, provider, seconds):
        response = client.get("/v1/server-info")
        assert response.status_code == 200
        info = response.json()
        assert (info["scorer"], info["scorer_cooldown_seconds"]) == (provider, seconds)

    app = create_app(settings, enable_background=False)
    with TestClient(app, headers=headers) as client:
        score(app, "first", "腾讯发布业绩指引")
        assert_status(client, "codex", 60)
        deadline = app.state.db.get_meta(pipeline._KIMI_COOLDOWN_KEY)
        assert parse_datetime(deadline) == start + timedelta(seconds=60)

    elapsed = 20
    restarted = create_app(settings, enable_background=False)
    with TestClient(restarted, headers=headers) as client:
        assert_status(client, "codex", 40)
        score(restarted, "second", "英伟达宣布收购芯片制造商")
        assert calls == ["kimi", "codex", "codex"]

        elapsed = 60
        assert_status(client, "kimi", 0)
        score(restarted, "third", "苹果推出首款折叠屏手机")
        assert calls == ["kimi", "codex", "codex", "kimi"]

    expired = create_app(settings, enable_background=False)
    assert expired.state.ingestion.scorer_status() == ("kimi", 0)


def test_missing_kimi_executable_is_retried_after_restart(db, tmp_path, monkeypatch):
    def run(provider, prompt, timeout):
        if provider == "kimi":
            raise FileNotFoundError(provider)
        return "[]"

    monkeypatch.setattr(llm_cli, "run_llm", run)
    settings = replace(settings_for(tmp_path), scorer="kimi")
    service = pipeline.IngestionService(db, Mock(), settings)
    service.news.add_many([RawNews("first", "芯片产业新进展", "", "Reuters", utc_now())])
    assert service.score_pending() == 1
    assert service.active_scorer == "codex"
    assert db.get_meta(pipeline._KIMI_COOLDOWN_KEY) is None
    assert pipeline.IngestionService(db, Mock(), settings).scorer_status() == ("kimi", 0)
