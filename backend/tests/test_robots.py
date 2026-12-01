import pytest

from app.public_feeds import USER_AGENT
from app.robots import RobotsRules


@pytest.mark.parametrize("rules,target,allowed", [
    ("Disallow: /feeds/*", "/feeds/rss.xml", False),
    ("Disallow: /feeds/*", "/feeds/", False),
    ("Disallow: /*.json$", "/a.json", False),
    ("Disallow: /*.json$", "/a.json.gz", True),
    ("Disallow: /*.json$", "/a.json/extra", True),
    ("Disallow: /*.json$", "/a.json?full=1", True),
    ("Disallow: /*.json$", "/a.json#fragment", False),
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
