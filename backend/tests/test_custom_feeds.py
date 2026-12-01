from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app import collectors, public_feeds
from app.config import _custom_feeds, get_settings
from app.main import create_app
from app.pipeline import BackendScheduler, IngestionService
from conftest import settings_for


def test_pipe_trims_names_and_normalizes_urls():
    feeds = _custom_feeds(" News Desk |HTTPS://EXAMPLE.ORG:443/feed#top,Other|https://example.org/feed,"
                          "news desk|http://example.org/atom")
    assert [(f.name, f.url) for f in feeds] == [
        ("News Desk", "https://example.org/feed"), ("news desk", "http://example.org/atom"),
    ]
    assert len({f.source_id for f in feeds}) == 2
    assert feeds[0].source_id == _custom_feeds("Renamed|https://example.org/feed")[0].source_id


def test_json_skips_bad_entries(caplog):
    feeds = _custom_feeds(' [null,{},{"name":"A, B","url":"https://example.org/a,b"}]')
    assert [f.name for f in feeds] == ["A, B"]
    assert len(caplog.records) == 2


@pytest.mark.parametrize("bad", ["truncated", "|http://example.org", "F|file:///x", "F|javascript:x",
                                 "F|ftp://example.org", "F|data:text/plain,o", "F|https://user@example.org",
                                 "F|http://[", "F|https://", "F|http://example.org:99999", "F|https://bad host"])
def test_invalid_entry_preserves_sibling(bad, caplog):
    assert [f.name for f in _custom_feeds(bad + ",Desk|https://example.org")] == ["Desk"]
    assert "Ignoring invalid" in caplog.text


def test_malformed_json_does_not_prevent_startup(monkeypatch, caplog):
    monkeypatch.setenv("CUSTOM_RSS_FEEDS", '[{"name":')
    get_settings.cache_clear()
    try:
        assert get_settings().custom_rss_feeds == ()
    finally:
        get_settings.cache_clear()
    assert "malformed" in caplog.text


def test_only_custom_scheduling_and_diagnostics(db, tmp_path, monkeypatch):
    feeds = _custom_feeds("CNBC Top News|https://example.org/a,Other|https://example.org/b,Hide|https://example.org/c")
    settings = replace(settings_for(tmp_path, "fixture"), enable_cn_flash_feeds=False, enable_global_rss_feeds=False,
                       enable_community_feeds=False, custom_rss_feeds=feeds,
                       disabled_news_sources=frozenset({feeds[1].source_id, "hide"}))
    assert settings.enabled_ingest_intervals == {"custom": settings.ingest_interval_sec}
    scheduler = BackendScheduler(db, IngestionService(db, Mock(), settings))
    monkeypatch.setattr(scheduler.scheduler, "start", lambda: None)
    scheduler.start()
    assert scheduler.scheduler.get_job("news-ingestion-custom")
    assert collectors.configured_news_sources([], "", settings=settings) == {feeds[0].source_id}
    fetch = Mock(return_value=[])
    monkeypatch.setattr(collectors, "_collect_custom_feed", fetch)
    assert collectors.collect_news([], db=db, settings=settings) == ([], [feeds[0].source_id])
    fetch.assert_called_once_with(feeds[0])
    with TestClient(create_app(settings, db=db, enable_background=False)) as client:
        result = client.get("/v1/diagnostics", headers={"X-Api-Token": settings.api_token})
    assert result.status_code == 200
    sources = result.json()["sources"]
    assert sources["enabled_news_sources"] == [feeds[0].source_id]
    assert sources["custom_rss_feeds"] == [{"id": f.source_id, "name": f.name} for f in feeds]
    assert sources["health"][feeds[0].source_id]["status"] == "ok"
    assert not any(sources[k] for k in ("enable_cn_flash_feeds", "enable_global_rss_feeds", "enable_community_feeds"))


@pytest.mark.parametrize("failure", ["timeout", "oversize", "http"])
def test_failed_feed_is_isolated(failure, db, tmp_path, monkeypatch, caplog):
    feeds = _custom_feeds("Bad|https://example.org/bad,Desk|https://example.org/atom")
    settings = replace(settings_for(tmp_path), custom_rss_feeds=feeds)

    @contextmanager
    def stream(method, url, *, timeout, **kwargs):
        assert timeout == public_feeds.REQUEST_TIMEOUT
        status = 200
        body = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Markets open</title></entry></feed>'
        if url == feeds[0].url:
            if failure == "timeout":
                raise httpx.ReadTimeout("fixture")
            if failure == "oversize":
                body = b"x" * (public_feeds.MAX_RESPONSE_BYTES + 1)
            if failure == "http":
                status = 503
        yield httpx.Response(status, content=body, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "stream", stream)
    items, successes = collectors.collect_news([], group="custom", settings=settings, db=db)
    assert [item.source_name for item in items] == ["Desk"]
    assert successes == [feeds[1].source_id]
    health = db.source_health()
    assert health[feeds[1].source_id]["status"] == "ok"
    assert health[feeds[0].source_id]["error_count"] == 1
    assert feeds[0].source_id in caplog.text
