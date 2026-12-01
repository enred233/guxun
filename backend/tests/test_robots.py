import pytest
import httpx

from app import collectors, public_feeds
from app.config import _custom_feeds
from app.public_feeds import USER_AGENT, PublicFeed
from app.robots import RobotsRules


@pytest.fixture(autouse=True)
def isolated_feed_states(monkeypatch):
    monkeypatch.setattr(public_feeds, "_states", {})


@pytest.mark.parametrize("rules,target,allowed", [
    ("Disallow: /feeds/*", "/feeds/rss.xml", False),
    ("Disallow: /feeds/*", "/feeds/", False),
    ("Disallow: /*.json$", "/a.json", False),
    ("Disallow: /*.json$", "/a.json.gz", True),
    ("Disallow: /*.json$", "/a.json/extra", True),
    ("Disallow: /*.json$", "/a.json?full=1", True),
    ("Disallow: /*.json$", "/a.json#fragment", False),
    ("Disallow: *.xml$", "/feeds/news.xml", False),
    ("Disallow: *.xml$", "/feeds/news.xml.gz", True),
    ("Disallow: /a*?private=*", "/a/b?private=1", False),
    ("Disallow: /a\nAllow: /a/b", "/a/bc", True),
    ("Allow: /a\nDisallow: /a/b", "/a/bc", False),
    ("Disallow: /a/*\nAllow: /a/*", "/a/b", True),
    ("Allow: /a/*\nDisallow: /a/*", "/a/b", True),
    ("Disallow: /abc*bc$", "/abc", True),
    ("Disallow: /a*b*c$", "/abbbc", False),
    ("Disallow: /市场/%62%2f", "/%E5%B8%82%E5%9C%BA/b%2F", False),
    ("Disallow: /a%2Fb", "/a/b", True),
    ("Disallow: /a%2Ab%24$", "/a*b$", False),
    ("Disallow: /feeds/news?url=https%3A%2F%2Fexample.com", "/feeds/news?url=https://example.com", False),
    ("Disallow: /feeds/news?url=https://example.com", "/feeds/news?url=https%3A%2F%2Fexample.com", False),
    ("Disallow: /", "/robots.txt", True),
])
def test_wildcards_and_rule_precedence(rules, target, allowed):
    robots = RobotsRules.parse("User-agent: *\n" + rules, USER_AGENT)
    assert robots.allows("https://example.org" + target) is allowed


def test_specific_groups_merge_and_override_the_wildcard_group():
    robots = RobotsRules.parse("""
        User-agent: *
        Disallow: /
        User-agent: OtherBot
        User-agent: STOCK-NEWS-APP
        Disallow: /first
        User-agent: stock-news-app
        Disallow: /second # independent group
        User-agent: OtherBot
        Disallow: /other
    """, USER_AGENT)
    assert not robots.allows("https://example.org/first")
    assert not robots.allows("https://example.org/second")
    assert robots.allows("https://example.org/other")


def _robots_response(url, text):
    return httpx.Response(200, text=text, request=httpx.Request("GET", url))


def _public_feed(url):
    return PublicFeed("r4-robots-probe", url, "rss", "en", lambda _response: [])


@pytest.mark.parametrize("rules,url,allowed", [
    ("Disallow: *.xml$", "https://example.org/feeds/news.xml", False),
    ("Disallow: /feeds/news?url=https%3A%2F%2Fexample.com",
     "https://example.org/feeds/news?url=https://example.com", False),
    ("Disallow: /feeds/rss.xml\nAllow: /feeds/rss.xml", "https://example.org/feeds/rss.xml", True),
])
def test_public_and_custom_collectors_honor_rfc9309_rules(monkeypatch, rules, url, allowed):
    fetched = []

    def download(target, params=None):
        fetched.append(target)
        if str(target).endswith("/robots.txt"):
            return _robots_response(target, "User-agent: *\n" + rules)
        return httpx.Response(200, content=b"<rss/>", request=httpx.Request("GET", str(target)))

    monkeypatch.setattr(public_feeds, "download_feed", download)
    monkeypatch.setattr(collectors, "download_feed", download)
    feed = _public_feed(url)
    public_feeds._states[feed.name] = public_feeds._FeedState()
    custom, = _custom_feeds("Desk|" + url)
    if allowed:
        public_feeds.collect_public_feed(feed)
        assert fetched == ["https://example.org/robots.txt", url]
        fetched.clear()
        collectors._collect_custom_feed(custom)
        assert fetched == ["https://example.org/robots.txt", url]
    else:
        with pytest.raises(PermissionError):
            public_feeds.collect_public_feed(feed)
        with pytest.raises(PermissionError):
            collectors._collect_custom_feed(custom)
        assert fetched == ["https://example.org/robots.txt", "https://example.org/robots.txt"]
