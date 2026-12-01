from __future__ import annotations

import calendar
import hashlib
import html
import logging
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import feedparser
import httpx
from stocknews_scoring import RawNews

from .timeutil import parse_datetime, utc_now

logger = logging.getLogger(__name__)
USER_AGENT = "stock-news-app/0.2 (personal research; public feeds only)"
POLL_INTERVAL = 300
COOLDOWN = 1800
ROBOTS_REFRESH = 86400
REQUEST_TIMEOUT = 5
COLLECTION_TIMEOUT = 12
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_BLOCKED_TITLE = re.compile(
    r"[稳穩][赚賺]|[内內]幕|加[群裙]|[荐薦]股|[带帶][单單]|拉[群裙]|投[资資]指[导導]|"
    r"微信群|交流[群裙]|[进進入]群|群[号號]|扫码|掃碼|包赚|包賺|暴富|每日牛股|会员专享|會員專享|广告|廣告|"
    r"(?:股票|个股|個股|ETF).{0,12}(?:推[荐薦]一下|推[荐薦]下)|"
    r"\b(?:stock picks?|trade alerts?|guaranteed (?:returns?|profits?)|join (?:our |my )?(?:discord|telegram|group)|"
    r"sign up|promo code|affiliate link|sponsored|paid partnership|hot stock picks?|buy .{1,40} now|"
    r"breakout and swing trade ideas|insider (?:tip|information|signal))\b",
    re.IGNORECASE,
)
_PERSONAL_OR_LINK = re.compile(
    r"https?://|www\.|(?<!\w)@[\w.-]+|[\w.+-]+@[\w.-]+\.\w+|"
    r"(?<!\d)(?:\+86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)|"
    r"(?<!\d)\+1[ -]?\(?\d{3}\)?[ -]?\d{3}[ -]?\d{4}(?!\d)",
    re.I,
)
_MARKET_TITLE = re.compile(
    r"\b(?:stocks?|share prices?|equity|equities|earnings|dividends?|ipo|buybacks?|nasdaq|nyse|s&p\s*500|"
    r"wall street|market (?:cap|selloff|rally)|spac|fed rate|acquir(?:e|es|ed)|acquisition|merger|"
    r"bankrupt(?:cy)?|(?:sec|ftc) (?:ban|blocks?|sues)|(?:nvidia|nvda|jensen huang|tencent|alibaba|tesla)|"
    r"shares (?:rise|fall|drop))\b|"
    r"\$[A-Z]{2,6}\b|[AH]\s*股|港股|美股|股市|股[票价價]|[沪滬]指|[沪滬][深市]|上[证證]|深[证證]|[创創][业業]板|"
    r"[财財][报報]|[涨漲]停|跌停|上[涨漲]|[涨漲]幅|收[购購]|增持|[减減]持|[资資]本市[场場]|"
    r"[纳納]斯[达達]克|英[伟偉][达達]|[黄黃]仁[勋勳]|[恒恆]指|[标標]普|[腾騰][讯訊]|小米|茅台|阿里巴巴|比[亚亞]迪",
    re.IGNORECASE,
)
_OFF_TOPIC = re.compile(r"^\s*(?:show hn|ask hn):|\b(?:stock images?|stock photos?|stock footage|stock rom)\b", re.I)
_MARKUP = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class FeedEntry:
    title: object
    url: str | None
    published_at: datetime | None


@dataclass(frozen=True)
class PublicFeed:
    name: str
    url: str
    source_type: str
    lang: str
    parse: Callable[[httpx.Response], list[FeedEntry]]
    params: tuple[dict[str, str] | None, ...] = (None,)


@dataclass
class _FeedState:
    next_poll: float = 0
    restricted: bool = False
    robots_until: float = 0
    robots: RobotFileParser | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def normalize_title(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = _MARKUP.sub(" ", html.unescape(value))
    value = unicodedata.normalize("NFKC", value)
    value = "".join(" " if char.isspace() else char for char in value if not unicodedata.category(char).startswith("C") or char.isspace())
    return " ".join(value.split())


def _rss_entries(response: httpx.Response, host: str, path_pattern: str) -> list[FeedEntry]:
    feed = feedparser.parse(response.content)
    if not feed.version and not feed.entries:
        raise ValueError("Invalid public RSS feed")
    entries = []
    for row in feed.entries:
        try:
            link = urlsplit(row.get("link") or "")
            match = re.fullmatch(path_pattern, link.path) if link.scheme == "https" and link.netloc == host else None
            url = f"https://{host}{match[1]}" if match else None
        except ValueError:
            url = None
        stamp = row.get("published_parsed") or row.get("updated_parsed")
        published_at = datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc) if stamp else None
        entries.append(FeedEntry(row.get("title"), url, published_at))
    return entries


def _v2ex(response: httpx.Response) -> list[FeedEntry]:
    return _rss_entries(response, "www.v2ex.com", r"(/t/[0-9]+)/?")


def _elite_trader(response: httpx.Response) -> list[FeedEntry]:
    entries = _rss_entries(response, "www.elitetrader.com", r"(/et/threads/[a-z0-9-]+\.\d+/)")
    return [
        FeedEntry(entry.title, re.sub(r"/[^/]+\.(\d+)/$", r"/\1/", entry.url) if entry.url else None, entry.published_at)
        for entry in entries
    ]


def _hacker_news(response: httpx.Response) -> list[FeedEntry]:
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("hits"), list):
        raise ValueError("Invalid Hacker News response")
    entries = []
    for hit in payload["hits"]:
        if not isinstance(hit, dict):
            continue
        post_id = hit.get("objectID")
        url = f"https://news.ycombinator.com/item?id={post_id}" if isinstance(post_id, str) and re.fullmatch(r"[0-9]+", post_id) else None
        try:
            stamp = parse_datetime(hit["created_at"])
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            stamp = None
        entries.append(FeedEntry(hit.get("title"), url, stamp))
    return entries


PUBLIC_FEEDS = (
    PublicFeed("V2EX 投资社区", "https://www.v2ex.com/feed/invest.xml", "social", "zh", _v2ex),
    PublicFeed(
        "Hacker News 科技投资社区", "https://hn.algolia.com/api/v1/search_by_date", "social", "en", _hacker_news,
        tuple({"query": query, "tags": "story", "numericFilters": "points>=5", "hitsPerPage": "25"}
              for query in ("stock", "earnings")),
    ),
    PublicFeed("Elite Trader 交易社区", "https://www.elitetrader.com/et/forums/wall-st-news.44/index.rss", "social", "en", _elite_trader),
)
_states = {feed.name: _FeedState() for feed in PUBLIC_FEEDS}


def normalize_entries(feed: PublicFeed, entries: list[FeedEntry], now: datetime) -> tuple[list[RawNews], int, int]:
    cutoff = now - timedelta(days=7)
    latest = now + timedelta(minutes=15)
    items: dict[str, RawNews] = {}
    filtered = expired = 0
    for entry in entries:
        title = normalize_title(entry.title)
        if (
            len(title) < 8 or not entry.url or not entry.published_at or entry.published_at > latest
            or _BLOCKED_TITLE.search(title) or _PERSONAL_OR_LINK.search(title)
            or (feed.source_type == "social" and (_OFF_TOPIC.search(title) or not _MARKET_TITLE.search(title)))
        ):
            filtered += 1
            continue
        if entry.published_at < cutoff:
            expired += 1
            continue
        items[entry.url] = RawNews(
            id=hashlib.sha1(f"{feed.name}|{entry.url}".encode("utf-8")).hexdigest(),
            title=title[:500], summary="", source_name=feed.name, source_url=entry.url, published_at=entry.published_at,
            source_type=feed.source_type, lang=feed.lang,
        )
    return list(items.values()), filtered, expired


def download_feed(url: str, params: dict[str, str] | None = None) -> httpx.Response:
    # Each request has a fresh cookie jar. A login challenge or redirect is a source failure.
    deadline = monotonic() + REQUEST_TIMEOUT
    with httpx.stream("GET", url, params=params, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT) as response:
        if response.is_error or response.is_redirect:
            return response
        size = 0
        chunks = []
        for chunk in response.iter_bytes():
            if monotonic() >= deadline:
                raise TimeoutError("Public feed response exceeded time limit")
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ValueError("Public feed response exceeded size limit")
            chunks.append(chunk)
        headers = {name: value for name, value in response.headers.items() if name not in {"content-encoding", "content-length"}}
        return httpx.Response(response.status_code, headers=headers, content=b"".join(chunks), request=response.request)


def check_feed_robots(name: str, url: str, params: tuple[dict[str, str] | None, ...] = (None,)) -> None:
    state = _states.setdefault(name, _FeedState())
    with state.lock:
        robots = _cached_robots(url, state)
    if not all(robots.can_fetch(USER_AGENT, str(httpx.URL(url, params=query)) if query else url) for query in params):
        raise PermissionError("robots.txt disallows feed")


def _cached_robots(url: str, state: _FeedState) -> RobotFileParser:
    if state.robots is None or monotonic() >= state.robots_until:
        origin = urlsplit(url)
        response = download_feed(f"{origin.scheme}://{origin.netloc}/robots.txt")
        robots = RobotFileParser()
        if response.status_code in (404, 410):
            robots.parse([])
        else:
            response.raise_for_status()
            if "html" in response.headers.get("content-type", "").lower():
                raise ValueError("Unexpected public feed robots response")
            robots.parse(response.text.splitlines())
        state.robots = robots
        state.robots_until = monotonic() + ROBOTS_REFRESH
    return state.robots


def retry_after(response: httpx.Response) -> float:
    value = response.headers.get("Retry-After", "")
    if value.isascii() and value.isdecimal() and len(value) < 10:
        return float(value)
    try:
        return (parsedate_to_datetime(value).astimezone(timezone.utc) - utc_now()).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return 0


def public_cooldown(name: str) -> float:
    state = _states.get(name)
    if state is None or not state.restricted:
        return 0
    return max(0, state.next_poll - monotonic())


def collect_public_feed(feed: PublicFeed) -> list[RawNews] | None:
    state = _states[feed.name]
    with state.lock:
        if monotonic() < state.next_poll:
            return None
        state.next_poll = monotonic() + POLL_INTERVAL
        state.restricted = False
    try:
        check_feed_robots(feed.name, feed.url, feed.params)
        entries = []
        for params in feed.params:
            response = download_feed(feed.url, params)
            response.raise_for_status()
            entries.extend(feed.parse(response))
        items, filtered, expired = normalize_entries(feed, entries, utc_now())
        logger.info("Public news source %s: seen=%d filtered=%d expired=%d emitted=%d", feed.name, len(entries), filtered, expired, len(items))
        return items
    except Exception as exc:
        response = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
        blocked = response is not None and response.status_code in (401, 403, 429, 503)
        if blocked or isinstance(exc, PermissionError):
            delay = max(COOLDOWN, retry_after(response) if response is not None else 0)
            with state.lock:
                state.next_poll = monotonic() + delay
                state.restricted = True
        logger.warning("Public news source %s failed (%s)", feed.name, response.status_code if response is not None else type(exc).__name__)
        raise
