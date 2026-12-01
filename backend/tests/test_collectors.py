from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from functools import partial

import httpx
import pytest

from app import collectors, flash_feeds
from app.collectors import parse_rss
from app.eastmoney import EastmoneyClient
from app.flash_pool import FlashPool
from app.news_store import NewsStore
from app.timeutil import utc_now


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Sample</title>
<item><title>NVIDIA announces new chip</title><link>https://example.com/nvda-1</link>
<pubDate>Tue, 24 Nov 2026 01:00:00 GMT</pubDate><description><![CDATA[<b>New</b> chip details]]></description></item>
<item><title>Apple updates forecast</title><link>https://example.com/aapl-1</link>
<pubDate>Tue, 24 Nov 2026 00:00:00 GMT</pubDate><description>Forecast details</description></item>
</channel></rss>"""


def test_rss_sample_is_normalized() -> None:
    items = parse_rss(RSS_SAMPLE, "Sample RSS", ["NVDA.US"])
    assert len(items) == 2
    assert items[0].title == "NVIDIA announces new chip"
    assert items[0].summary == "New chip details"
    assert items[0].source_url == "https://example.com/nvda-1"
    assert items[0].instrument_hints == ["NVDA.US"]
    assert items[0].published_at.isoformat() == "2026-11-24T01:00:00+00:00"
    assert len(items[0].id) == 40


def test_rss_rejects_non_feed_html_but_accepts_empty_feed() -> None:
    with pytest.raises(ValueError, match="recognized news feed"):
        parse_rss(b"<html><title>Request blocked</title></html>", "Sample RSS")
    assert parse_rss(b'<rss version="2.0"><channel><title>Sample</title></channel></rss>', "Sample RSS") == []


def test_finnhub_news_passes_auth_in_header_only(monkeypatch) -> None:
    def get(url, *, params, headers, timeout):
        request = httpx.Request("GET", url, params=params, headers=headers)
        assert request.url.path == "/api/v1/company-news"
        assert "token" not in request.url.params
        assert request.headers["X-Finnhub-Token"] == "test-only"
        return httpx.Response(200, json=[], request=request)

    monkeypatch.setattr(collectors.httpx, "get", get)
    assert collectors._finnhub("NVDA", "test-only") == []


@pytest.mark.parametrize(("name", "payload", "title", "summary", "url"), [
    ("财联社电报", {"data": {"roll_data": [{"ctime": 1795478400, "title": "", "content": "电报正文"}]}},
     "电报正文", "电报正文", None),
    ("东方财富全球快讯", {"data": {"fastNewsList": [{"showTime": "2026-11-24 08:00:00", "title": "东财快讯",
                                                     "summary": "报道", "code": "123"}]}},
     "东财快讯", "东财快讯", "https://finance.eastmoney.com/a/123.html"),
    ("新浪全球快讯", {"result": {"data": {"feed": {"list": [{"create_time": "2026-11-24 08:00:00",
                                                             "rich_text": "新浪报道"}]}}}},
     "新浪报道", "新浪报道", None),
])
def test_flash_http_timeouts_and_normalization(monkeypatch, name, payload, title, summary, url):
    def respond(request):
        assert str(request.url).split("?")[0] == flash_feeds.FLASH_URLS[name]
        assert request.extensions["timeout"] == {"connect": 5, "read": 10, "write": 10, "pool": 10}
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    [item] = collectors._flash_news(name)
    published = datetime(2026, 11, 24, tzinfo=timezone.utc)
    assert (item.title, item.summary, item.source_name, item.source_url) == (title, summary, name, url)
    assert item.published_at == published
    assert item.id == collectors.make_news_id(name, url, title + published.isoformat())


def test_flash_total_timeout_cancels_trickling_response(monkeypatch):
    closed = []

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(100):
                await asyncio.sleep(0.01)
                yield b" "

        async def aclose(self):
            closed.append(True)

    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Trickle()))
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    monkeypatch.setattr(flash_feeds, "HTTP_TOTAL_SECONDS", 0.05)
    with pytest.raises(TimeoutError):
        collectors._flash_news("新浪全球快讯")
    assert closed


@pytest.mark.parametrize(("second", "count"), [({"content": "新的卫星发射进展"}, 2),
                                              ({"ctime": "bad", "content": "无效记录"}, 1)])
def test_cls_bad_row_isolated_from_source_health(db, monkeypatch, caplog, second, count):
    name = "财联社电报"
    stamp = int(utc_now().timestamp())
    rows = [{"ctime": stamp, "title": "煤炭矿区安全检查", "content": "今日公布检查安排"},
            {"ctime": stamp, **second}]

    async def download(_):
        return {"data": {"roll_data": rows}}

    monkeypatch.setattr(flash_feeds, "_download", download)
    provider = EastmoneyClient(sleeper=lambda _: None)
    monkeypatch.setattr(collectors, "_flash_pool", FlashPool())
    monkeypatch.setattr(collectors, "_flash_clients", {name: provider})
    items, successes = collectors.collect_news([], group="fast", db=db)
    assert NewsStore(db).add_many(items) == (count, 0)
    assert items[0].title == "煤炭矿区安全检查"
    if count == 2:
        assert items[1].title == items[1].summary == second["content"]
    else:
        assert "skipped 1 malformed rows" in caplog.text
    assert successes == [name] and provider.failures == 0
    health = db.source_health()[name]
    assert (health["status"], health["error_count"], health["cooldown_until"]) == ("ok", 0, None)

    async def invalid_response(_):
        return {"data": {"roll_data": {}}}

    monkeypatch.setattr(flash_feeds, "_download", invalid_response)
    assert collectors.collect_news([], group="fast", db=db) == ([], [])
    assert db.source_health()[name]["error_count"] == 1
