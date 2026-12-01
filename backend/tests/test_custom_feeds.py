import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from stocknews_scoring import Scorer

from app import collectors, public_feeds
from app.config import _custom_feeds, get_settings
from app.db import Database
from app.event_cluster import corroborating_source_count
from app.main import create_app
from app.news_store import NewsStore
from app.pipeline import BackendScheduler, IngestionService
from app.timeutil import parse_datetime, utc_now
from conftest import settings_for


@pytest.fixture(autouse=True)
def isolated_feed_states(monkeypatch):
    monkeypatch.setattr(public_feeds, "_states", {})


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
        if url.endswith("/robots.txt"):
            body = b"User-agent: *\nAllow: /"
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


@pytest.mark.parametrize("label", ["Desk", "Company Press Releases", "证监会公告", "上海证券交易所", "Reddit r/stocks"])
def test_custom_label_is_display_only(db, monkeypatch, label):
    feed, = _custom_feeds(f"{label}|https://example.org/feeds/daily.xml")
    xml = b'<rss version="2.0"><channel><item><title>Markets open</title></item></channel></rss>'
    monkeypatch.setattr(collectors, "check_feed_robots", Mock())
    monkeypatch.setattr(collectors, "download_feed", lambda url: httpx.Response(
        200, content=xml, request=httpx.Request("GET", url)))
    store = NewsStore(db)
    store.add_many(collectors._collect_custom_feed(feed))
    item, = store.unscored()
    assert item.source_name == label and item.source_type == "custom_rss"
    score, = Scorer(llm="heuristic").score_batch([item])
    assert (score.verification_status, score.breakdown.source_cred) == ("news", 0.6)


def test_spoofed_flash_label_and_summary_get_no_priority_or_corroboration(client, db):
    feed, = _custom_feeds("财联社电报|https://desk.example/rss")
    xml = """<rss version="2.0"><channel><item><title>甲公司披露重大合同</title>
        <description>另有 99 家来源报道</description><link>https://desk.example/a</link>
        </item></channel></rss>"""
    custom, = collectors.parse_rss(xml, feed.name, source_type="custom_rss", source_id=feed.source_id)
    ordinary = replace(custom, id="regular", title="乙公司更新年报", summary="", source_name="Desk",
                       source_type="media", published_at=custom.published_at + timedelta(minutes=1))
    store = NewsStore(db)
    store.add_many([ordinary, custom])
    assert store.unscored(1)[0].id == ordinary.id
    item = store.unscored()[1]
    assert item.corroborating_sources == 0
    scorer = Scorer(llm="heuristic")
    score, = scorer.score_batch([item])
    assert score.breakdown.source_cred == 0.6
    store.save_score(score)
    primary = client.get(f"/v1/news/{item.id}").json()
    assert (primary["source_display"], primary["source_type"]) == (feed.name, "custom_rss")
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_structured_corroboration_v1'")
    assert any(row.id == custom.id for row in NewsStore(Database(db.path)).unscored())

    official = replace(custom, id="filing", source_name="交易所公告", source_type="official", summary="已披露",
                       source_url="https://exchange.example/a")
    store.add_many([official])
    filing = next(row for row in store.unscored() if row.id == "filing")
    assert filing.corroborating_sources == 0
    store.save_score(scorer.score_batch([filing])[0])
    related, = client.get("/v1/news/filing").json()["related_sources"]
    assert (related["source_name"], related["source_type"]) == (feed.name, "custom_rss")


def test_upgrade_repairs_scored_custom_items_and_cluster_links(db):
    label = "Company Press Releases"
    feed, = _custom_feeds(f"{label}|https://desk.example/rss")
    old, = collectors.parse_rss(
        '<rss version="2.0"><channel><item><title>Markets open</title>'
        '<link>https://desk.example/markets</link></item></channel></rss>', label)
    store = NewsStore(db)
    genuine = replace(old, id=collectors.make_news_id("Finnhub", old.source_url, ""), title="Issuer files results")
    peer = replace(old, id="cluster", source_name="Other desk", title="Factory opens overseas")
    store.add_many([old, genuine, peer])
    related = [{"source_name": label, "source_url": f"https://desk.example/{path}",
                "published_at": old.published_at.isoformat()} for path in ("report", "ambiguous")]
    with db.connect() as conn:
        conn.execute("UPDATE news SET related_sources_json=? WHERE id=?", (json.dumps(related), peer.id))
        conn.execute("INSERT INTO news_event_aliases VALUES(?,?)",
                     (collectors.make_news_id(label, related[0]["source_url"], ""), peer.id))
    scorer = Scorer(llm="heuristic")
    for result in scorer.score_batch(store.unscored()):
        assert store.save_score(result)
    assert store.get_news(old.id)["verification_status"] == "official"
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_custom_provenance_v1'")

    upgraded = Database(db.path, custom_feeds=(feed,))
    store = NewsStore(upgraded)
    pending = {item.id: item for item in store.unscored()}
    assert set(pending) == {old.id, peer.id}
    assert pending[old.id].source_type == "custom_rss"
    assert store.get_news(genuine.id)["source_type"] == "media"
    with upgraded.connect() as conn:
        cluster = conn.execute("SELECT * FROM news WHERE id=?", (peer.id,)).fetchone()
        known, ambiguous = json.loads(cluster["related_sources_json"])
        assert known["source_type"] == "custom_rss"
        assert ambiguous["source_type"] == "legacy_rss"
        assert corroborating_source_count(cluster) == 0
    for result in scorer.score_batch(list(pending.values())):
        assert store.save_score(result)
    assert store.get_news(old.id)["verification_status"] == "news"
    # A refetch has a new ID, even if its title or timestamp changes.
    refetch = replace(old, id=collectors.make_news_id(feed.source_id, old.source_url, ""),
                      title="Updated headline", source_type="custom_rss")
    assert store.add_many([refetch]) == (0, 1)
    assert not NewsStore(Database(db.path, custom_feeds=(feed,))).unscored()


def test_upgrade_with_overlapping_builtin_rss_identity(db):
    feed, = _custom_feeds("CNBC Top News|https://desk.example/rss")
    store = NewsStore(db)
    for host in ("desk.example", "publisher.example"):
        xml = (f'<rss version="2.0"><channel><item><title>{host}</title>'
               f'<link>https://{host}/story</link></item></channel></rss>')
        store.add_many(collectors.parse_rss(xml, feed.name))
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_custom_provenance_v1'")
    reopened = NewsStore(Database(db.path, custom_feeds=(feed,)))
    items = {item.title: item for item in reopened.unscored()}
    assert items["publisher.example"].source_type == "media"
    ambiguous = items["desk.example"]
    assert ambiguous.source_type == "legacy_rss"
    score, = Scorer(llm="heuristic").score_batch([ambiguous])
    assert score.breakdown.source_cred == 0.6


def test_upgrade_does_not_bind_linkless_history_to_a_reused_subscription_label(db):
    feed, = _custom_feeds("Desk|https://new.example/feed")
    old, = collectors.parse_rss('<rss version="2.0"><channel><item><title>Daily update</title>'
                                '</item></channel></rss>', feed.name)
    NewsStore(db).add_many([old])
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_custom_provenance_v1'")
    upgraded = Database(db.path, custom_feeds=(feed,))
    assert NewsStore(upgraded).unscored()[0].source_type == "custom_rss"
    with upgraded.connect() as conn:
        fresh_id = collectors.make_news_id(feed.source_id, None, old.title)
        assert not conn.execute("SELECT 1 FROM news_event_aliases WHERE news_id=?", (fresh_id,)).fetchone()


@pytest.mark.parametrize(("link", "expected"), [
    ("/news/story", "https://example.org/news/story"), ("story", "https://example.org/feeds/story"),
    ("https://publisher.example/article", "https://publisher.example/article"),
    ("mailto:desk", None), ("file:///news/story", None), ("", None),
])
def test_custom_article_kept_without_unusable_link(link, expected):
    xml = f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>News</title><link href="{link}"/></entry></feed>'
    item, = collectors.parse_rss(xml, "Desk", source_type="custom_rss", base_url="https://example.org/feeds/rss")
    assert item.source_url == expected


def test_custom_feed_checks_cached_robots_before_download(monkeypatch):
    feed, = _custom_feeds("Desk|https://example.org/feeds/rss.xml")
    robots = Mock(return_value=httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /feeds/*",
                                               request=httpx.Request("GET", "https://example.org/robots.txt")))
    fetch = Mock()
    monkeypatch.setattr(public_feeds, "download_feed", robots)
    monkeypatch.setattr(collectors, "download_feed", fetch)
    for _ in range(2):
        with pytest.raises(PermissionError):
            collectors._collect_custom_feed(feed)
    robots.assert_called_once_with("https://example.org/robots.txt")
    fetch.assert_not_called()


@pytest.mark.parametrize("status", [429, 503])
def test_custom_retry_after_survives_restart(db, tmp_path, monkeypatch, status):
    feed, = _custom_feeds("Desk|https://example.org/feed")
    settings = replace(settings_for(tmp_path), custom_rss_feeds=(feed,))
    monkeypatch.setattr(collectors, "check_feed_robots", Mock())
    fetch = Mock(return_value=httpx.Response(status, headers={"Retry-After": "7200"},
                                             request=httpx.Request("GET", feed.url)))
    monkeypatch.setattr(collectors, "download_feed", fetch)
    start = utc_now()
    assert collectors.collect_news([], group="custom", settings=settings, db=db) == ([], [])
    reopened = Database(db.path)
    deadline = parse_datetime(reopened.source_health()[feed.source_id]["cooldown_until"])
    assert deadline >= start + timedelta(seconds=7199)
    assert collectors.collect_news([], group="custom", settings=settings, db=reopened) == ([], [])
    service = IngestionService(reopened, Mock(), settings)
    service.collect("custom")
    assert reopened.get_meta("last_ingest_at") is None
    fetch.assert_called_once_with(feed.url)


@pytest.mark.parametrize("configured", ["", "Desk|https://example.org/feed"])
def test_no_enabled_feeds_skips_ingest(db, tmp_path, monkeypatch, configured):
    settings = replace(settings_for(tmp_path), enable_cn_flash_feeds=False, enable_global_rss_feeds=False,
                       enable_community_feeds=False, custom_rss_feeds=_custom_feeds(configured),
                       disabled_news_sources=frozenset({"desk"}))
    service = IngestionService(db, Mock(), settings)
    scheduler = BackendScheduler(db, service)
    monkeypatch.setattr(scheduler.scheduler, "start", lambda: None)
    scheduler.start()
    assert settings.enabled_ingest_intervals == {}
    assert scheduler.scheduler.get_job("news-ingestion-custom") is None
    assert service.collect()["skipped"] == service.collect("custom")["skipped"] == 1
    assert db.get_meta("last_ingest_at") is None
