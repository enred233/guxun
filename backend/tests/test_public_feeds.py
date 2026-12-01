from __future__ import annotations

import gzip
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import collectors, news_store, public_feeds
from app.main import create_app

from conftest import settings_for


FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 24, 18, tzinfo=timezone.utc)
V2EX, HACKER_NEWS, ELITE_TRADER = public_feeds.PUBLIC_FEEDS
RECORDED = {
    V2EX.name: ("r5_v2ex.xml", "https://www.v2ex.com/t/1259386"),
    HACKER_NEWS.name: ("r5_hacker_news.json", "https://news.ycombinator.com/item?id=50626861"),
    ELITE_TRADER.name: ("r5_elite_trader.xml", "https://www.elitetrader.com/et/threads/392183/"),
}


def recorded_response(feed: public_feeds.PublicFeed) -> httpx.Response:
    fixture, _ = RECORDED[feed.name]
    return httpx.Response(200, content=(FIXTURES / fixture).read_bytes(), request=httpx.Request("GET", feed.url))


@pytest.fixture(autouse=True)
def isolated_feed_states(monkeypatch):
    monkeypatch.setattr(public_feeds, "_states", {feed.name: public_feeds._FeedState() for feed in public_feeds.PUBLIC_FEEDS})
    monkeypatch.setattr(public_feeds, "utc_now", lambda: NOW)


@pytest.mark.parametrize("feed", public_feeds.PUBLIC_FEEDS, ids=RECORDED)
def test_recorded_feed_items_are_title_only_and_canonical(feed):
    entries = feed.parse(recorded_response(feed))
    rows, filtered, expired = public_feeds.normalize_entries(feed, entries, NOW)
    assert (len(rows), filtered, expired) == (1, 0, 0)
    assert rows[0].source_name == feed.name
    assert rows[0].source_type == "social"
    assert rows[0].lang == feed.lang
    assert rows[0].source_url == RECORDED[feed.name][1]
    assert rows[0].author is None and rows[0].summary == ""
    assert rows[0].published_at < NOW
    assert public_feeds.normalize_entries(feed, entries * 2, NOW)[0] == rows


@pytest.mark.parametrize("title", [
    "A 股​高手稳賺，在评论区加群",
    "港股據說有內幕消息", "v2 股票的交流群，欢迎进入", "美股每日牛股投资指导",
    "这周有哪些港股 ETF 推荐下？", "Join our Discord for Nvidia stock picks", "New stock app, use this promo code",
    "Nvidia stock email fixture@example.com", "Nvidia stock followed by @fixture_user",
    "美股讨论，联系 138-0000-0000", "Open source software and stock images", "Show HN: Nvidia stock tracker",
])
def test_guardrails_drop_promotion_personal_details_and_off_topic_titles(title):
    entry = public_feeds.FeedEntry(title, "https://www.v2ex.com/t/1", NOW)
    assert public_feeds.normalize_entries(V2EX, [entry], NOW) == ([], 1, 0)


@pytest.mark.parametrize("title,cleaned", [
    (" &lt;b&gt;Ａ股  沪指走低&lt;/b&gt; &amp; 北向资金动向 ", "A股 沪指走低 & 北向资金动向"),
    ("港股騰訊調整遊戲收入預期", "港股騰訊調整遊戲收入預期"),
    ("Jensen says he wants back in Nvidia", "Jensen says he wants back in Nvidia"),
])
def test_cleaned_market_titles_survive(title, cleaned):
    entry = public_feeds.FeedEntry(title, "https://www.v2ex.com/t/1", NOW)
    rows, filtered, expired = public_feeds.normalize_entries(V2EX, [entry], NOW)
    assert (filtered, expired) == (0, 0)
    assert rows[0].title == cleaned


def test_bad_and_expired_items_are_counted_separately():
    entries = [
        public_feeds.FeedEntry("港股腾讯调整利润预期", "https://www.v2ex.com/t/1", NOW - timedelta(days=8)),
        public_feeds.FeedEntry("港股腾讯调整利润预期", None, NOW),
        public_feeds.FeedEntry("港股腾讯调整利润预期", "https://www.v2ex.com/t/2", None),
    ]
    assert public_feeds.normalize_entries(V2EX, entries, NOW) == ([], 2, 1)


def test_hacker_news_ignores_personal_fields_and_checks_post_ids():
    hit = {
        "objectID": "1234", "title": "Nvidia stock rally", "created_at": NOW.isoformat(), "author": "fixture-user",
        "story_text": "fixture biography", "url": "https://example.com/users/fixture-user",
    }
    payload = {"hits": [hit, {**hit, "objectID": "123&author=fixture-user"}]}
    response = httpx.Response(200, json=payload)
    rows, filtered, _ = public_feeds.normalize_entries(HACKER_NEWS, HACKER_NEWS.parse(response), NOW)
    assert filtered == 1
    assert rows[0].author is None and rows[0].summary == ""
    assert rows[0].source_url == "https://news.ycombinator.com/item?id=1234"


def test_gzip_response_is_decoded_only_once(monkeypatch):
    body = b"User-agent: *\nAllow: /\n"

    @contextmanager
    def stream(method, url, **kwargs):
        yield httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(body),
                             request=httpx.Request(method, url))

    monkeypatch.setattr(public_feeds.httpx, "stream", stream)
    assert public_feeds.download_feed("https://example.com/robots.txt").content == body


def test_public_collector_checks_each_query_before_fetching_the_feed(monkeypatch):
    requests = []

    def download(url, params=None):
        requests.append(url)
        rules = "User-agent: *\nDisallow: /api/*?query=earnings&*"
        return httpx.Response(200, text=rules, request=httpx.Request("GET", url))

    monkeypatch.setattr(public_feeds, "download_feed", download)
    with pytest.raises(PermissionError):
        public_feeds.collect_public_feed(HACKER_NEWS)
    assert requests == ["https://hn.algolia.com/robots.txt"]


@pytest.mark.parametrize("status", [404, 410, 200])
def test_missing_robots_allows_feeds_but_html_is_rejected(monkeypatch, status):
    monkeypatch.setattr(public_feeds, "download_feed", lambda url: httpx.Response(
        status, headers={"content-type": "text/html"}, text="<html></html>", request=httpx.Request("GET", url),
    ))
    if status == 200:
        with pytest.raises(ValueError, match="robots response"):
            public_feeds.check_feed_robots(V2EX.name, V2EX.url)
    else:
        public_feeds.check_feed_robots(V2EX.name, V2EX.url)


def test_source_polling_cooldown_honors_retry_after(monkeypatch):
    tick = [1.0]
    requests = []
    monkeypatch.setattr(public_feeds, "monotonic", lambda: tick[0])

    def download(url, params=None):
        requests.append(url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /", request=httpx.Request("GET", url))
        if tick[0] <= 1 + 3600:
            return httpx.Response(429, headers={"Retry-After": "3600"}, request=httpx.Request("GET", url))
        return recorded_response(V2EX)

    monkeypatch.setattr(public_feeds, "download_feed", download)
    with pytest.raises(httpx.HTTPStatusError):
        public_feeds.collect_public_feed(V2EX)
    tick[0] += public_feeds.POLL_INTERVAL
    assert public_feeds.collect_public_feed(V2EX) is None
    tick[0] = 3602.0
    assert len(public_feeds.collect_public_feed(V2EX)) == 1
    assert public_feeds.collect_public_feed(V2EX) is None
    assert requests == ["https://www.v2ex.com/robots.txt", V2EX.url, V2EX.url]


def test_independent_feed_failure_and_health_use_real_pipeline(db, tmp_path, monkeypatch):
    retired_sources = {"Reddit r/stocks", "Reddit r/wallstreetbets"}
    for source in retired_sources:
        db.record_source_error(source)
    monkeypatch.setattr(collectors, "_flash_news", lambda _: [])
    monkeypatch.setattr(collectors, "_stock_news", lambda *_: [])
    monkeypatch.setattr(collectors, "_stock_notices", lambda *_: [])
    monkeypatch.setattr(collectors, "utc_now", lambda: NOW)
    monkeypatch.setattr(news_store, "utc_now", lambda: NOW)
    empty_rss = b'<rss version="2.0"><channel><title>Empty</title></channel></rss>'
    monkeypatch.setattr(collectors.httpx, "get", lambda url, **_: httpx.Response(
        200, content=empty_rss, request=httpx.Request("GET", url),
    ))
    urls = {feed.url: feed for feed in public_feeds.PUBLIC_FEEDS}

    def download(url, params=None):
        if url.endswith("/robots.txt"):
            rules = "Allow: /et/\nDisallow: /et/*.rss$" if "elitetrader" in url else "Allow: /"
            return httpx.Response(200, text=f"User-agent: *\n{rules}", request=httpx.Request("GET", url))
        assert url != ELITE_TRADER.url
        return recorded_response(urls[url])

    monkeypatch.setattr(public_feeds, "download_feed", download)
    settings = settings_for(tmp_path, token="fixture-token")
    app = create_app(settings, db=db, enable_background=False)
    headers = {"X-Api-Token": settings.api_token}
    with TestClient(app) as client:
        assert app.state.ingestion.collect()["added"] == 2
        assert app.state.ingestion.score_pending() == 2
        health = client.get("/v1/server-info", headers=headers).json()["sources"]
        display = client.get("/v1/news", params={"sort": "time"}, headers=headers).json()["items"]
    assert health[V2EX.name]["last_success_at"] and health[HACKER_NEWS.name]["last_success_at"]
    assert health[ELITE_TRADER.name]["last_error"] == "PermissionError"
    assert health[ELITE_TRADER.name]["status"] == "cooling"
    assert health[ELITE_TRADER.name]["error_count"] == 1 and health[ELITE_TRADER.name]["last_success_at"] is None
    assert health["财联社电报"]["last_success_at"]
    assert all(health[source]["error_count"] == 1 and health[source]["status"] == "down" for source in retired_sources)
    assert {item["source_display"] for item in display} == {V2EX.name, HACKER_NEWS.name}
    assert {item["source_type"] for item in display} == {"social"}
    assert all(item["is_rumor"] and item["credibility"] <= 35 and item["author"] is None for item in display)
