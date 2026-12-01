"""Recover provenance from the collector identities used before custom feeds had their own IDs."""
import json
from collections import defaultdict
from urllib.parse import urlsplit

from .collectors import FLASH_URLS, PUBLIC_FEEDS, RSS_FEEDS, _article_url, make_news_id
from .migration_rows import valid_news_rows


def _builtin_identity_possible(name, lang=None):
    # These collectors also hashed their display label and article URL. Finnhub used a
    # fixed prefix even when the stored display label was a third-party publisher.
    if name in FLASH_URLS or name in {"东方财富个股新闻", "东方财富公告", "Google News 港股"}:
        return lang in (None, "zh")
    return (name in RSS_FEEDS or name in {"Finnhub", "Google News", "Google News 中文传闻", "Google News Rumors"}
            or name.startswith("Yahoo Finance ") or any(feed.name == name for feed in PUBLIC_FEEDS)
            or name.casefold().startswith("reddit r/"))


def _same_origin(url, feed):
    try:
        link, base = urlsplit(url or ""), urlsplit(feed.url)
        default_port = {"https": 443, "http": 80}
        return (link.scheme == base.scheme and link.hostname == base.hostname
                and (link.port or default_port.get(link.scheme)) == (base.port or default_port.get(base.scheme)))
    except ValueError:
        return False


def migrate_custom_provenance(conn, feeds):
    by_name = defaultdict(list)
    for feed in feeds:
        by_name[feed.name].append(feed)

    def remember_new_id(name, url, event_id):
        # A label can be reused after a URL change. Require an attributable absolute
        # article link before binding a historical identity to a current subscription.
        candidates = [feed for feed in by_name[name] if _same_origin(url, feed)]
        if len(candidates) == 1:
            feed = candidates[0]
            link = _article_url(feed.url, url)
            if link:
                new_id = make_news_id(feed.source_id, link, "")
                conn.execute("""INSERT OR IGNORE INTO news_event_aliases(news_id,event_id)
                                SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM news WHERE id=?)""",
                             (new_id, event_id, new_id))

    for row in valid_news_rows(conn.execute("SELECT * FROM news")):
        name, url, title = row["source_name"], row["source_url"], row["title_original"] or row["title"]
        recovered_type = row["source_type"]
        if (recovered_type == "media" and row["lang"] == ("zh" if name == "Google News 中文传闻" else "en")
                and row["id"] == make_news_id(name, url, title)):
            if not _builtin_identity_possible(name, row["lang"]):
                recovered_type = "custom_rss"
                remember_new_id(name, url, row["id"])
            elif any(_same_origin(url, feed) for feed in by_name[name]):
                recovered_type = "legacy_rss"
        sources = json.loads(row["related_sources_json"])
        changed = False
        for source in sources:
            name, url = source["source_name"], source.get("source_url")
            if source.get("source_type") or not url:
                continue
            old_id = make_news_id(name, url, "")
            member = conn.execute("SELECT 1 FROM news_event_aliases WHERE news_id=? AND event_id=?",
                                  (old_id, row["id"])).fetchone()
            if member and not _builtin_identity_possible(name):
                source["source_type"] = "custom_rss"
                remember_new_id(name, url, row["id"])
                changed = True
            elif any(_same_origin(url, feed) for feed in by_name[name]):
                # A related link lacks the original type/title. The configured feed could
                # have supplied it, but the same publisher can also be syndicated by a
                # built-in feed. Preserve the attribution and withhold independent credit.
                source["source_type"] = "legacy_rss"
                changed = True
        if recovered_type != row["source_type"] or changed:
            conn.execute("""UPDATE news SET source_type=?,related_sources_json=?,scored_at=NULL,
                            verification_status=NULL,credibility=NULL,score_breakdown_json=NULL,
                            impact_score=NULL,model_version=NULL WHERE id=?""",
                         (recovered_type, json.dumps(sources, ensure_ascii=False), row["id"]))
