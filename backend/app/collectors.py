from __future__ import annotations

import calendar
import hashlib
import html
import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx
from stocknews_scoring import RawNews

from .config import CustomFeed, Settings, get_settings
from .db import Database
from .eastmoney import EastmoneyCircuitOpen, EastmoneyClient, akshare_spacing, eastmoney_client
from .flash_feeds import FLASH_URLS, flash_rows
from .flash_pool import FlashPool
from .public_feeds import (
    COLLECTION_TIMEOUT, PUBLIC_FEEDS, USER_AGENT, check_feed_robots, collect_public_feed, download_feed,
    public_cooldown, retry_after,
)
from .timeutil import utc_now

logger = logging.getLogger(__name__)
RSS_FEEDS = {
    "CNBC Top News": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "CNBC Technology": "https://www.cnbc.com/id/19854910/device/rss/rss.html",
    "CNBC Earnings": "https://www.cnbc.com/id/15839069/device/rss/rss.html",
    "WSJ Markets": "https://feeds.a.dj.com/rss/RSSMarketsMain.xml",
}
NEWS_SOURCE_IDS = {
    "财联社电报": "cls",
    "东方财富全球快讯": "eastmoney_flash",
    "新浪全球快讯": "sina_flash",
    "东方财富个股新闻": "eastmoney_news",
    "东方财富公告": "eastmoney_notices",
    "CNBC Top News": "cnbc_top",
    "CNBC Technology": "cnbc_technology",
    "CNBC Earnings": "cnbc_earnings",
    "WSJ Markets": "wsj_markets",
    "Yahoo Finance": "yahoo_finance",
    "Google News": "google_news",
    "Google News 港股": "google_news",
    "Google News 传闻": "google_news",
    "Finnhub": "finnhub",
    "V2EX 投资社区": "v2ex",
    "Hacker News 科技投资社区": "hacker_news",
    "Elite Trader 交易社区": "elite_trader",
}
RUMOR_QUERIES = ['"据知情人士" 股价', '"reportedly" "in talks" stock', '"people familiar with the matter" shares']
_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="news-source")
_custom_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="custom-rss")
_flash_pool = FlashPool()
_public_executor = ThreadPoolExecutor(max_workers=len(PUBLIC_FEEDS), thread_name_prefix="public-news-source")
_flash_clients = {name: eastmoney_client if name == "东方财富全球快讯" else EastmoneyClient(spacing=akshare_spacing)
                  for name in FLASH_URLS}


def make_news_id(source_name: str, source_url: str | None, title: str) -> str:
    return hashlib.sha1(f"{source_name}|{source_url or title}".encode("utf-8")).hexdigest()


def clean_html(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(re.sub(r"<[^>]+>", " ", value))
    return " ".join(text.split())


def _feed_datetime(entry: dict[str, Any]) -> datetime:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
    return utc_now()


def _article_url(base_url: str, link: str | None) -> str | None:
    if not link or not link.strip():
        return None
    try:
        url = urljoin(base_url, link.strip())
        parsed = urlsplit(url)
        # Accessing port also rejects malformed or out-of-range explicit ports.
        if (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.port != 0
                and not any(c.isspace() for c in parsed.netloc)):
            return url
    except ValueError:
        pass
    return None


def parse_rss(content: bytes | str, source_name: str, instrument_hints: list[str] | None = None,
              source_type: str = "media", *, base_url: str | None = None, source_id: str | None = None) -> list[RawNews]:
    feed = feedparser.parse(content)
    if not feed.version and not feed.entries:
        raise ValueError("Response does not contain a recognized news feed")
    items = []
    for entry in feed.entries:
        title = clean_html(entry.get("title"))
        if not title:
            continue
        url = _article_url(base_url, entry.get("link")) if base_url else entry.get("link")
        items.append(RawNews(
            id=make_news_id(source_id or source_name, url, title), title=title,
            summary=clean_html(entry.get("summary") or entry.get("description"))[:4000],
            source_name=source_name, source_url=url, author=entry.get("author"),
            published_at=_feed_datetime(entry), source_type=source_type,
            lang="zh" if source_type == "media" and source_name == "Google News 中文传闻" else "en",
            instrument_hints=instrument_hints or [],
        ))
    return items


def _ak_datetime(date_value: Any, time_value: Any = None) -> datetime:
    text = " ".join(str(value) for value in (date_value, time_value) if value is not None).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
        return (parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai")) if parsed.tzinfo is None else parsed).astimezone(timezone.utc)
    except ValueError:
        return utc_now()


def _rows(frame: Any) -> list[dict[str, Any]]:
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def _flash_news(source_name: str) -> list[RawNews]:
    items = []
    for headline, content, stamp, url in flash_rows(source_name):
        title = str(headline or content or "").strip()
        summary = str(content or title).strip()
        if not title:
            continue
        published = _ak_datetime(stamp)
        items.append(RawNews(
            id=make_news_id(source_name, url, title + published.isoformat()), title=title, summary=summary,
            source_name=source_name, source_url=url, published_at=published, source_type="media", lang="zh",
        ))
    return items


def _stock_news(symbol: str, instrument_id: str) -> list[RawNews]:
    import akshare as ak

    source_name = "东方财富个股新闻"
    items = []
    frame = eastmoney_client.call(ak.stock_news_em, symbol=symbol)
    for row in _rows(frame):
        title = str(row.get("新闻标题") or "").strip()
        if not title:
            continue
        url = row.get("新闻链接")
        published = _ak_datetime(row.get("发布时间"))
        items.append(RawNews(
            id=make_news_id(source_name, url, title), title=title,
            summary=str(row.get("新闻内容") or "")[:4000], source_name=source_name,
            source_url=url, author=row.get("文章来源"), published_at=published, lang="zh",
            instrument_hints=[instrument_id],
        ))
    return items


def parse_stock_notices(frame: Any, instrument_id: str) -> list[RawNews]:
    source_name = "东方财富公告"
    items = []
    rows = _rows(frame) if hasattr(frame, "astype") else frame
    for row in rows:
        title = str(row.get("公告标题") or row.get("标题") or "").strip()
        if not title:
            continue
        url = row.get("网址") or row.get("公告链接") or row.get("链接")
        notice_type = str(row.get("公告类型") or "公司公告").strip()
        company = str(row.get("名称") or "").strip()
        summary = "；".join(value for value in (company, notice_type, title) if value)
        published = _ak_datetime(row.get("公告日期") or row.get("公告时间") or row.get("日期"))
        items.append(RawNews(
            id=make_news_id(source_name, url, title + instrument_id), title=title[:500], summary=summary[:4000],
            source_name=source_name, source_url=url, author=company or None, published_at=published,
            source_type="official", lang="zh", instrument_hints=[instrument_id],
        ))
    return items


def parse_notice_payload(payload: dict[str, Any], symbol: str, instrument_id: str) -> list[RawNews]:
    rows = []
    for entry in (payload.get("data") or {}).get("list", []):
        codes = entry.get("codes") or []
        company = next((code for code in codes if code.get("stock_code") == symbol), codes[0] if codes else {})
        columns = entry.get("columns") or []
        art_code = entry.get("art_code")
        rows.append({
            "代码": symbol,
            "名称": company.get("short_name"),
            "公告标题": entry.get("title"),
            "公告类型": (columns[0] if columns else {}).get("column_name"),
            "公告日期": entry.get("notice_date"),
            "网址": f"https://data.eastmoney.com/notices/detail/{symbol}/{art_code}.html" if art_code else None,
        })
    return parse_stock_notices(rows, instrument_id)


def _stock_notices(symbol: str, instrument_id: str) -> list[RawNews]:
    today = utc_now().astimezone(ZoneInfo("Asia/Shanghai")).date()
    with httpx.Client(timeout=15) as client:
        response = eastmoney_client.get(client, "https://np-anotice-stock.eastmoney.com/api/security/ann", params={
            "sr": "-1", "page_size": "100", "page_index": "1", "ann_type": "A", "client_source": "web",
            "f_node": "0", "s_node": "0", "stock_list": symbol,
            "begin_time": (today - timedelta(days=7)).isoformat(), "end_time": today.isoformat(),
        })
    return parse_notice_payload(response.json(), symbol, instrument_id)


def _finnhub(symbol: str, api_key: str) -> list[RawNews]:
    today = utc_now().date()
    response = httpx.get("https://finnhub.io/api/v1/company-news", params={
        "symbol": symbol, "from": (today - timedelta(days=2)).isoformat(), "to": today.isoformat(),
    }, headers={"X-Finnhub-Token": api_key}, timeout=15)
    response.raise_for_status()
    items = []
    for row in response.json():
        title = str(row.get("headline") or "").strip()
        if not title:
            continue
        url = row.get("url")
        items.append(RawNews(
            id=make_news_id("Finnhub", url, title), title=title, summary=str(row.get("summary") or "")[:4000],
            source_name=row.get("source") or "Finnhub", source_url=url,
            published_at=datetime.fromtimestamp(row.get("datetime", utc_now().timestamp()), tz=timezone.utc),
            lang="en", instrument_hints=[f"{symbol}.US"],
        ))
    return items


def _collect_custom_feed(feed: CustomFeed) -> list[RawNews]:
    check_feed_robots(feed.source_id, feed.url)
    response = download_feed(feed.url)
    response.raise_for_status()
    return parse_rss(response.content, feed.name, source_type="custom_rss", base_url=feed.url, source_id=feed.source_id)


def _regular_tasks(watchlist: list[dict[str, Any]], finnhub_api_key: str) -> dict[str, Callable]:
    tasks: dict[str, Callable[[], list[RawNews]]] = {}

    for watch in watchlist:
        instrument = watch["instrument"]
        if instrument["market"] == "A":
            tasks[f"东方财富个股新闻:{instrument['symbol']}"] = lambda item=instrument: _stock_news(item["symbol"], item["id"])
            tasks[f"东方财富公告:{instrument['symbol']}"] = lambda item=instrument: _stock_notices(item["symbol"], item["id"])

    def rss_call(url: str, name: str, hints: list[str] | None = None, lang: str = "en") -> Callable[[], list[RawNews]]:
        def call() -> list[RawNews]:
            response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True)
            response.raise_for_status()
            items = parse_rss(response.content, name, hints)
            if lang == "zh":
                for item in items:
                    item.lang = "zh"
            return items
        return call

    for name, url in RSS_FEEDS.items():
        tasks[name] = rss_call(url, name)
    for watch in watchlist:
        instrument = watch["instrument"]
        if instrument["market"] == "US":
            symbol = instrument["symbol"]
            tasks[f"Yahoo Finance:{symbol}"] = rss_call(
                f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}", f"Yahoo Finance {symbol}", [instrument["id"]],
            )
            if finnhub_api_key:
                tasks[f"Finnhub:{symbol}"] = lambda symbol=symbol: _finnhub(symbol, finnhub_api_key)
        if instrument["market"] == "US":
            query = f'"{instrument.get("name_en") or instrument.get("name_zh") or instrument["symbol"]}" stock'
            url = "https://news.google.com/rss/search?" + str(httpx.QueryParams({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}))
            tasks[f"Google News:{instrument['id']}"] = rss_call(url, "Google News", [instrument["id"]])
        if instrument["market"] == "HK":
            query = f'"{instrument.get("name_zh") or instrument["symbol"]}" 港股'
            url = "https://news.google.com/rss/search?" + str(httpx.QueryParams({"q": query, "hl": "zh-CN", "gl": "HK", "ceid": "HK:zh-Hans"}))
            tasks[f"Google News 港股:{instrument['id']}"] = rss_call(url, "Google News 港股", [instrument["id"]], lang="zh")
    for index, query in enumerate(RUMOR_QUERIES):
        lang = "zh-CN" if index == 0 else "en-US"
        ceid = "CN:zh-Hans" if index == 0 else "US:en"
        url = "https://news.google.com/rss/search?" + str(httpx.QueryParams({"q": query, "hl": lang, "gl": "CN" if index == 0 else "US", "ceid": ceid}))
        tasks[f"Google News 传闻:{index}"] = rss_call(url, "Google News 中文传闻" if index == 0 else "Google News Rumors")
    return tasks


def _source_enabled(settings: Settings, name: str) -> bool:
    # Match the scheduler name, the source family, and the display name used on articles.
    family, _, detail = name.partition(":")
    source_id = NEWS_SOURCE_IDS.get(family, family)
    aliases = [name, family, source_id]
    if source_id == "google_news":
        aliases.append("Google News")
        if family == "Google News 传闻":
            aliases.append("Google News 中文传闻" if detail == "0" else "Google News Rumors")
    if source_id == "yahoo_finance" and detail:
        aliases.append(f"Yahoo Finance {detail}")
    return settings.news_source_enabled(*aliases)


def configured_news_sources(
    watchlist: list[dict], finnhub_api_key: str, *, settings: Settings | None = None,
) -> set[str]:
    settings = settings or get_settings()
    groups = settings.enabled_ingest_intervals
    sources = set()
    if "fast" in groups:
        sources.update(FLASH_URLS)
    if "regular" in groups:
        sources.update(_regular_tasks(watchlist, finnhub_api_key))
    if "community" in groups:
        sources.update(feed.name for feed in PUBLIC_FEEDS)
    enabled = {name for name in sources if _source_enabled(settings, name)}
    enabled.update(feed.source_id for feed in settings.enabled_custom_feeds)
    return enabled


def collect_news(
    watchlist: list[dict[str, Any]], finnhub_api_key: str = "", *,
    group: str = "all", db: Database | None = None, record_error: Callable[[str], None] | None = None,
    settings: Settings | None = None,
) -> tuple[list[RawNews], list[str]]:
    settings = settings or get_settings()
    groups = {name for name in settings.enabled_ingest_intervals if group in {"all", name}}
    futures: dict[str, Future[list[RawNews]]] = {}
    collected: list[RawNews] = []
    successes: list[str] = []
    cutoff = utc_now() - timedelta(days=7)

    def admit(name: str) -> bool:
        return _source_enabled(settings, name) and (db is None or db.begin_source_attempt(name))

    def failed(name: str, exc: Exception) -> None:
        if db is not None:
            provider = _flash_clients.get(name)
            if name.startswith(("东方财富个股新闻:", "东方财富公告:")):
                provider = eastmoney_client
            delay = max(0, provider.open_until - provider.clock()) if provider else public_cooldown(name)
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 503):
                delay = max(delay, retry_after(exc.response))
            db.record_source_error(name, exc, retry_after=delay)
        if record_error is not None:
            record_error(name)

    flash_clients = {name for name in _flash_clients if "fast" in groups and admit(name)}
    flash = _flash_pool.start(_flash_clients, _flash_news, flash_clients) if flash_clients else None
    try:
        if "regular" in groups:
            futures.update({name: _executor.submit(call) for name, call in _regular_tasks(watchlist, finnhub_api_key).items()
                            if admit(name)})
        if "custom" in groups:
            for feed in settings.enabled_custom_feeds:
                if db is None or db.begin_source_attempt(feed.source_id):
                    futures[feed.source_id] = _custom_executor.submit(_collect_custom_feed, feed)
        public_deadline = monotonic() + COLLECTION_TIMEOUT
        public_futures = {feed.name: _public_executor.submit(collect_public_feed, feed) for feed in PUBLIC_FEEDS
                          if "community" in groups and admit(feed.name)}
    finally:
        if flash is not None:
            reports, failures = flash.collect()
            for name in _flash_clients:
                if name in reports:
                    collected.extend(item for item in reports[name] if item.published_at >= cutoff)
                    successes.append(name)
            for name, exc in failures.items():
                failed(name, exc)
            if db is not None:
                for name in flash_clients - reports.keys() - failures.keys():
                    db.release_source_probe(name)
    for name, future in futures.items():
        try:
            items = future.result(timeout=35)
            collected.extend(item for item in items if item.published_at >= cutoff)
            successes.append(name)
        except EastmoneyCircuitOpen:
            if db is not None:
                db.release_source_probe(name)
            continue
        except Exception as exc:
            failed(name, exc)
            error = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.warning("News source %s failed (%s)", name, error)
    for name, future in public_futures.items():
        try:
            items = future.result(timeout=max(0, public_deadline - monotonic()))
        except Exception as exc:
            future.cancel()
            failed(name, exc)
            continue
        if items is not None:
            collected.extend(items)
            successes.append(name)
        elif db is not None:
            db.release_source_probe(name)
    if db is not None:
        for name in successes:
            db.record_source_success(name)
    return collected, successes
