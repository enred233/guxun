from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from app import collectors
from app.pipeline import BackendScheduler, IngestionService
from app.timeutil import isoformat, utc_now
from conftest import settings_for


def test_scheduler_registers_independent_groups_and_score_poll(db, tmp_path, monkeypatch):
    settings = replace(settings_for(tmp_path), fast_ingest_interval_sec=8, ingest_interval_sec=210)
    service = IngestionService(db, Mock(), settings)
    backend = BackendScheduler(db, service)
    monkeypatch.setattr(backend.scheduler, "start", lambda: None)
    backend.start()
    for group, seconds in {"fast": 30, "regular": 210, "community": 300}.items():
        job = backend.scheduler.get_job(f"news-ingestion-{group}")
        assert job.args == (group,) and job.func == service.collect
        assert job.trigger.interval.total_seconds() == seconds
        assert job.max_instances == 1 and job.coalesce
    assert backend.scheduler.get_job("news-scoring").trigger.interval.total_seconds() == 30
    refresh = backend.scheduler.get_job("quote-refresh")
    assert refresh.func == service.refresh_quotes and refresh.trigger.interval.total_seconds() == 20
    assert refresh.max_instances == 1 and refresh.coalesce
    assert settings_for(tmp_path).ingest_intervals == {"fast": 60, "regular": 180, "community": 300}


def test_each_source_is_polled_only_in_its_group(monkeypatch):
    monkeypatch.setattr(collectors, "_flash_news", lambda name: [])
    monkeypatch.setattr(collectors, "_regular_tasks", lambda *_: {"RSS": lambda: []})
    monkeypatch.setattr(collectors, "collect_public_feed", lambda _: [])
    for group, expected in [
        ("fast", set(collectors.FLASH_URLS)), ("regular", {"RSS"}),
        ("community", {feed.name for feed in collectors.PUBLIC_FEEDS}),
    ]:
        assert set(collectors.collect_news([], group=group)[1]) == expected


def test_concurrent_provider_groups_share_request_spacing(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from test_eastmoney import Clock

    clock = Clock()
    spacing = collectors.akshare_spacing
    monkeypatch.setattr(spacing, "clock", clock)
    monkeypatch.setattr(spacing, "sleeper", clock.sleep)
    monkeypatch.setattr(spacing, "last_call", None)
    clients = list(collectors._flash_clients.values())
    assert collectors._flash_clients["东方财富全球快讯"] is collectors.eastmoney_client
    assert all(client.spacing is spacing for client in clients)
    starts = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(client.call, lambda: starts.append(clock())) for client in clients]
        for future in futures:
            future.result()
    assert sorted(starts) == [0, 3, 6]


def test_recent_scoring_counts_exclude_unknown_and_outside_window(db):
    now = utc_now()
    with db.connect() as conn:
        for i, (version, hours) in enumerate([
            ("kimi-v1", 1), ("kimi-v2", 2), ("codex-v2", 6),
            ("heuristic-v3", 7), ("legacy", 0),
            ("openai-gpt-5.4-mini/prompt-v4", 1),
        ]):
            stamp = isoformat(now - timedelta(hours=hours))
            conn.execute("""INSERT INTO news_score_history(news_id,scored_at,model_version,published_at,
                         title,summary,source_name,signal,instruments_json,impact_score)
                         VALUES(?,?,?,?,'','','','观望','[]',50)""", (str(i), stamp, version, stamp))
    assert db.scorer_counts_since(isoformat(now - timedelta(hours=6)), isoformat(now)) == {
        "openai": 1, "kimi": 2, "codex": 1, "heuristic": 0,
    }
