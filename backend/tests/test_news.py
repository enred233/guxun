from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import astuple, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from stocknews_scoring import InstrumentRef, RawNews, ScoreBreakdown, ScoreResult

from app.collectors import make_news_id
from app.db import Database
from app.news_store import NewsFilters, NewsStore, normalize_title
from app.timeutil import isoformat, utc_now


def raw(title: str, hours_ago: float = 1, suffix: str = "") -> RawNews:
    return RawNews(
        id=make_news_id("Test", f"https://example.com/{suffix or title}", title), title=title,
        summary="公开报道摘要", source_name="Test News", source_url=f"https://example.com/{suffix or title}",
        published_at=utc_now() - timedelta(hours=hours_ago), lang="en", instrument_hints=["NVDA.US"],
    )


def score(news_id: str, impact: float, rumor: bool = False) -> ScoreResult:
    return ScoreResult(
        news_id=news_id, title_zh="英伟达发布新芯片", signal="利好", reason="新产品可能改善市场预期",
        analysis="公司披露了新产品信息。后续需关注正式交付与业绩贡献，实际影响仍不确定。",
        instruments=[InstrumentRef("NVDA.US", 0.9)], is_rumor=rumor,
        verification_status="unverified" if rumor else "news", credibility=35 if rumor else None,
        sentiment=0.6, breakdown=ScoreBreakdown(0.6, 0.8, 0.7, None, 0.9),
        impact_score=impact, model_version="test-v1", event_type="product",
    )


def test_deduplication_keeps_earliest_and_counts(db: Database) -> None:
    store = NewsStore(db)
    start = datetime(2026, 11, 24, 15, tzinfo=timezone.utc)
    oldest = replace(raw("NVIDIA announces new chip", suffix="old"), published_at=start)
    exact = replace(raw(" NVIDIA announces  new chip! ", suffix="new"), published_at=start + timedelta(hours=1))
    similar = replace(raw("NVIDIA announces new chip today", suffix="similar"), published_at=start + timedelta(hours=2))
    added, duplicates = store.add_many([similar, exact, oldest])
    assert added == 1
    assert duplicates == 2
    rows = store.unscored()
    assert len(rows) == 1
    assert rows[0].id == oldest.id
    assert "家来源报道" not in rows[0].summary
    with db.connect() as conn:
        assert conn.execute("SELECT dup_count FROM news WHERE id=?", (oldest.id,)).fetchone()[0] == 2
    assert normalize_title("NVIDIA， 新芯片！") == "nvidia新芯片"


def test_later_older_duplicate_replaces_source(db: Database) -> None:
    store = NewsStore(db)
    newer = raw("A highly specific corporate announcement", hours_ago=1, suffix="newer-source")
    older = raw("A highly specific corporate announcement", hours_ago=4, suffix="older-source")
    store.add_many([newer])
    store.save_score(score(newer.id, 60))
    added, duplicates = store.add_many([older])
    assert added == 0
    assert duplicates == 1
    rows = store.unscored()
    assert len(rows) == 1
    assert rows[0].id == older.id
    assert rows[0].published_at == older.published_at


def test_scored_news_filters_decay_pagination_and_schema(client: TestClient, db: Database) -> None:
    store = NewsStore(db)
    older = raw("Older high impact chip news", hours_ago=12, suffix="older")
    newer = raw("Newer lower impact chip news", hours_ago=0.1, suffix="newer")
    rumor = raw("Unconfirmed chip supply rumor", hours_ago=0.2, suffix="rumor")
    store.add_many([older, newer, rumor])
    store.save_score(score(older.id, 90))
    store.save_score(score(newer.id, 70))
    store.save_score(score(rumor.id, 50, rumor=True))

    response = client.get("/v1/news", params={"limit": 1})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == newer.id
    assert body["items"][0]["impact_score"] == 70
    assert body["next_cursor"].endswith(".1")
    second = client.get("/v1/news", params={"limit": 1, "cursor": "1"})
    assert second.status_code == 200
    assert second.json()["items"][0]["id"] != newer.id
    detail = client.get(f"/v1/news/{newer.id}")
    assert detail.status_code == 200
    item = detail.json()
    assert item["title_original"] == newer.title
    assert item["analysis"]
    assert item["event_type"] == "product"
    assert item["lang"] == "en"
    assert item["score_breakdown"]["novelty"] == 0.8
    assert item["instruments"][0]["name_zh"] == "英伟达"
    assert item["instruments"][0]["market"] == "US"
    assert client.get("/v1/news", params={"include_rumors": False}).status_code == 200
    assert len(client.get("/v1/news", params={"include_rumors": False}).json()["items"]) == 2
    assert len(client.get("/v1/news", params={"instrument_id": "NVDA.US"}).json()["items"]) == 3
    assert len(client.get("/v1/news", params={"watchlist_only": True}).json()["items"]) == 3
    assert len(client.get("/v1/news", params={"market": "A"}).json()["items"]) == 0
    timed = client.get("/v1/news", params={"sort": "time", "hours": 1})
    assert timed.status_code == 200
    assert len(timed.json()["items"]) == 2
    assert client.get("/v1/news/not-found").status_code == 404


@pytest.mark.parametrize(("source_name", "source_display"), [
    ("Yahoo Finance NVDA", "雅虎财经"),
    ("CNBC Top News", "CNBC"),
    ("财联社电报", "财联社"),
    ("东方财富个股新闻", "东方财富"),
    ("东方财富公告", "东方财富"),
    ("东财公告", "东方财富"),
    ("新浪全球快讯", "新浪财经"),
    ("Test News", "Test News"),
])
def test_news_source_display(client: TestClient, db: Database, source_name: str, source_display: str) -> None:
    store = NewsStore(db)
    article = replace(raw("NVIDIA announces new chip"), source_name=source_name)
    store.add_many([article])
    store.save_score(score(article.id, 70))

    listed = client.get("/v1/news").json()["items"][0]
    detail = client.get(f"/v1/news/{article.id}").json()
    for item in (listed, detail):
        assert item["source_name"] == source_name
        assert item["source_display"] == source_display


def test_min_impact_filters_raw_scores_before_pagination(client: TestClient, db: Database) -> None:
    store = NewsStore(db)
    older = raw("NVIDIA opens a new laboratory", hours_ago=12, suffix="old")
    newer = raw("NVIDIA appoints a finance executive", hours_ago=0.1, suffix="new")
    below = raw("NVIDIA details software patch", hours_ago=0.2, suffix="below")
    store.add_many([older, newer, below])
    store.save_score(score(older.id, 90))
    store.save_score(score(newer.id, 70.5))
    store.save_score(score(below.id, 70.49))

    for scope in ({"watchlist_only": True}, {"instrument_id": "NVDA.US"}):
        params = {**scope, "min_impact": 70.5, "limit": 1}
        first = client.get("/v1/news", params=params).json()
        assert [item["id"] for item in first["items"]] == [newer.id]
        assert first["next_cursor"].endswith(".1")
        second = client.get("/v1/news", params={**params, "cursor": first["next_cursor"]}).json()
        assert [item["id"] for item in second["items"]] == [older.id]
        assert second["next_cursor"] is None
    assert client.get("/v1/news", params={"min_impact": -0.1}).status_code == 422
    assert client.get("/v1/news", params={"min_impact": 100.1}).status_code == 422


def test_impact_cursor_survives_rescore_and_filters_removed_members(client, db):
    store = NewsStore(db)
    stamp = utc_now()
    items = [replace(raw(title), id=key, published_at=stamp) for key, title in
             zip("ABCD", ("食品安全", "卫星发射", "医疗设备", "城市规划"))]
    assert store.add_many(items) == (4, 0)
    for item, impact in zip(items, (90, 80, 70, 60)):
        store.save_score(score(item.id, impact))
    params = {"min_impact": 50, "limit": 2}

    def page(**extra):
        response = client.get("/v1/news", params={**params, **extra})
        assert response.status_code == 200
        body = response.json()
        return [r["id"] for r in body["items"]], body["next_cursor"]

    first, cursor = page()
    assert first == ["A", "B"] and cursor.endswith(".2")
    assert page(cursor="2") == (["C", "D"], None)
    store.save_score(score("A", 40))
    store.save_score(score("D", 99))
    store.add_many([replace(raw("银行信贷"), id="E", published_at=stamp)])
    store.save_score(score("E", 100))
    assert page(cursor=cursor) == (["C", "D"], None)
    assert page()[0] == ["E", "D"]
    assert page(cursor="2") == (["B", "C"], None)
    store.save_score(score("C", 45))
    assert page(cursor=cursor) == (["D"], None)
    assert client.get("/v1/news", params={**params, "cursor": cursor, "watchlist_only": True}).status_code == 400
    with db.connect() as conn:
        conn.execute("UPDATE news_rank_snapshots SET expires_at='2000-01-01'")
    response = client.get("/v1/news", params={**params, "cursor": cursor})
    assert response.status_code == 400 and response.json()["error"] == "invalid_cursor"
    first, renewed = page()
    assert first == ["E", "D"] and page(cursor=renewed) == (["B"], None)


def test_pre_upgrade_rank_cursor_can_resume(client, db):
    item = raw("NVIDIA announces new chip")
    store = client.app.state.news
    store.add_many([item])
    store.save_score(score(item.id, 80))
    filters = NewsFilters(24, None, None, False, True, None)
    version = "0123456789abcdef01234567"
    with db.connect() as conn:
        conn.execute("INSERT INTO news_rank_snapshots(version,scope,ids,expires_at) VALUES(?,?,?,?)",
                     (version, json.dumps(astuple(filters)), json.dumps([item.id]), isoformat(utc_now() + timedelta(minutes=1))))
    response = client.get("/v1/news", params={"cursor": f"{version}.0"})
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["items"]] == [item.id]


def test_filtered_rank_cursor_keeps_original_watchlist_membership(client, db):
    store = client.app.state.news
    stamp = utc_now()
    db.remove_watchlist("TSLA.US")
    for key, title, instrument, impact in (("A", "食品安全", "NVDA.US", 90), ("B", "卫星发射", "AAPL.US", 80),
                                          ("C", "医疗设备", "NVDA.US", 70), ("D", "城市规划", "TSLA.US", 75)):
        store.add_many([replace(raw(title), id=key, published_at=stamp)])
        store.save_score(replace(score(key, impact), instruments=[InstrumentRef(instrument, .9)]))
    params = {"market": "US", "watchlist_only": True}
    page = client.get("/v1/news", params={**params, "limit": 1}).json()
    assert [item["id"] for item in page["items"]] == ["A"]
    db.add_watchlist("TSLA.US")
    db.remove_watchlist("AAPL.US")
    resumed = client.get("/v1/news", params={**params, "cursor": page["next_cursor"]}).json()
    assert [item["id"] for item in resumed["items"]] == ["C"]
    assert [item["id"] for item in client.get("/v1/news", params=params).json()["items"]] == ["A", "D", "C"]


def test_rank_cursor_sees_committed_sqlite_writer(client, db):
    store = client.app.state.news
    stamp = utc_now()
    for key, title, impact in (("A", "食品安全", 90), ("B", "卫星发射", 80), ("C", "医疗设备", 70)):
        store.add_many([replace(raw(title), id=key, published_at=stamp)])
        store.save_score(score(key, impact))
    with sqlite3.connect(db.path) as writer:
        writer.execute("UPDATE news SET impact_score=99 WHERE id='C'")
    page = client.get("/v1/news", params={"limit": 1}).json()
    assert [item["id"] for item in page["items"]] == ["C"]
    with sqlite3.connect(db.path) as writer:
        writer.execute("UPDATE news SET impact_score=65 WHERE id='C'")
    following = client.get("/v1/news", params={"cursor": page["next_cursor"]}).json()
    assert [item["id"] for item in following["items"]] == ["A", "B"]


def test_us_rank_cursor_survives_unrelated_bulk_sqlite_commit(client, db):
    store = client.app.state.news
    for key, title in (("North", "卫星发射"), ("South", "食品安全")):
        store.add_many([replace(raw(title), id=key)])
        store.save_score(score(key, 90 if key == "North" else 70))
    with db.connect() as conn:
        conn.executemany("""INSERT INTO news(id,title,title_norm,source_name,source_type,published_at,created_at,
            scored_at,impact_score) VALUES(?, '公告','公告','Reuters','news',?,?,?,60)""",
            [(f"other-{i}", *([isoformat(utc_now())] * 3)) for i in range(136)])
    params = {"market": "US", "limit": 1}
    with sqlite3.connect(db.path) as writer:
        writer.execute("UPDATE news SET impact_score=65 WHERE id LIKE 'other-%'")
        page = client.get("/v1/news", params=params).json()
        assert [r["id"] for r in page["items"]] == ["North"]
        params["cursor"] = page["next_cursor"]
        assert [r["id"] for r in client.get("/v1/news", params=params).json()["items"]] == ["South"]
    response = client.get("/v1/news", params=params)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["items"]] == ["South"]


def test_concurrent_first_page_cleanup_preserves_new_cursor(client, monkeypatch):
    store = client.app.state.news
    now = utc_now()
    monkeypatch.setattr("app.news_store.utc_now", lambda: now)
    for key, title in (("first", "卫星发射"), ("second", "食品安全")):
        store.add_many([replace(raw(title), id=key, published_at=now)])
        store.save_score(score(key, 80))

    def first_page(**filters):
        response = client.get("/v1/news", params={"limit": 1, **filters})
        assert response.status_code == 200
        return response.json()["next_cursor"]

    old = first_page()
    now += timedelta(minutes=31)
    assert client.get("/v1/news", params={"limit": 1, "cursor": old}).status_code == 400
    cleanup_ready, finish_cleanup = Event(), Event()
    unlink = Path.unlink
    impact_page = store.impact_page

    def pause_other_page(filters, *args):
        page = impact_page(filters, *args)
        if filters.min_impact == 50:
            cleanup_ready.set()
            assert finish_cleanup.wait(10)
        return page

    def pause_deletion(path, *args, **kwargs):
        if path.name == old.partition(".")[0]:
            cleanup_ready.set()
            assert finish_cleanup.wait(10)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", pause_deletion)
    monkeypatch.setattr(store, "impact_page", pause_other_page)
    with ThreadPoolExecutor(max_workers=1) as pool:
        other = pool.submit(first_page, min_impact=50)
        try:
            assert cleanup_ready.wait(10)
            cursor = first_page()
            params = {"limit": 1, "cursor": cursor}
            assert client.get("/v1/news", params=params).status_code == 200
        finally:
            finish_cleanup.set()
        assert other.result(timeout=10)
    resumed = client.get("/v1/news", params=params)
    assert resumed.status_code == 200
    assert [row["id"] for row in resumed.json()["items"]] == ["second"]


def test_impact_news_reserves_the_first_ten_for_qualified_items(client: TestClient, db: Database) -> None:
    store = NewsStore(db)
    published_at = utc_now() - timedelta(minutes=15)
    articles = [replace(raw(title), published_at=published_at) for title in (
        "Apple unveils new processor for upcoming tablets",
        "Tesla secures expansion permit for Texas factory",
        "Uber appoints chief legal officer",
        "AMD launches single-board embedded computer",
        "Intel tests water recycling at Arizona facility",
        "Tencent introduces passwordless login for games",
        "Microsoft adds accessibility tools to Windows",
        "Meta announces classroom collaboration kit",
        "Amazon opens new warehouse in Osaka",
        "Starbucks signs union wage agreement",
        "Coca-Cola updates packaging policy",
        "Costco revises supplier audit requirements",
    )]
    single = replace(raw("Qualcomm replacing antenna supplier"), published_at=published_at,
                     source_type="social", source_name="V2EX 投资社区")
    repeated = replace(raw("Walmart negotiating support from regional carriers"), published_at=published_at,
                       source_type="social", source_name="Hacker News 科技投资社区")
    qualified = replace(raw("Marvell negotiating optical component supply"), published_at=published_at,
                        source_type="social", source_name="Elite Trader 交易社区")
    below = replace(raw("Nvidia rollout of passive cooling system delayed"), published_at=published_at,
                    source_type="social", source_name="V2EX 投资社区")
    related = [
        replace(repeated, id="hn-repeat", source_url="https://example.com/hn-repeat"),
        replace(qualified, id="v2ex-copy", source_url="https://example.com/v2ex-copy", source_name=single.source_name),
        replace(below, id="et-copy", source_url="https://example.com/et-copy", source_name=qualified.source_name),
    ]
    related = [replace(post, published_at=published_at + timedelta(minutes=2)) for post in related]
    store.add_many([*articles, single, repeated, qualified, below, *related])
    for index, item in enumerate(articles):
        assert store.save_score(score(item.id, 65 - index))
    for item, impact in ((single, 100), (repeated, 99), (qualified, 70), (below, 69.9)):
        assert store.save_score(score(item.id, impact, rumor=True))
    # An old related source on a retained row cannot supply the current qualifying discussion.
    old_source = {
        "source_type": "social", "source_name": qualified.source_name, "source_url": "https://example.com/old",
        "published_at": isoformat(published_at - timedelta(hours=6, seconds=1)),
    }
    with db.connect() as conn:
        conn.execute("UPDATE news SET related_sources_json=? WHERE id=?", (json.dumps([old_source]), single.id))
    expected = [qualified.id, *(item.id for item in articles[:9]), single.id, repeated.id, below.id,
                *(item.id for item in articles[9:])]
    first = client.get("/v1/news", params={"limit": 7}).json()
    assert first["next_cursor"].endswith(".7")
    second = client.get("/v1/news", params={"limit": 6, "cursor": first["next_cursor"]}).json()
    assert second["next_cursor"].endswith(".13")
    third = client.get("/v1/news", params={"limit": 30, "cursor": second["next_cursor"]}).json()
    assert third["next_cursor"] is None
    assert [item["id"] for page in (first, second, third) for item in page["items"]] == expected
    assert first["items"][0]["verification_status"] == "unverified"
    assert [item["id"] for item in client.get("/v1/news", params={"include_rumors": False}).json()["items"]] == [
        item.id for item in articles
    ]
    # Vary the filter to leave 0, 1, 9, 10, or more eligible rows in the same dataset.
    for threshold, protected_count in ((95, 0), (70, 1), (58, 9), (57, 10), (0, 10)):
        eligible = [qualified.id] if threshold <= 70 else []
        eligible.extend(item.id for index, item in enumerate(articles) if 65 - index >= threshold)
        community = [single.id, repeated.id] + ([below.id] if threshold <= 69.9 else [])
        ordered = eligible[:protected_count] + community + eligible[protected_count:]
        for offset in range(0, len(ordered), 2):
            rows, total = store.list_news(min_impact=threshold, offset=offset, limit=2)
            assert total == len(ordered)
            page = client.get("/v1/news", params={"min_impact": threshold, "cursor": offset, "limit": 2}).json()
            assert [item["id"] for item in page["items"]] == [row["id"] for row in rows] == ordered[offset:offset + 2]
            assert (page["next_cursor"].endswith(f".{offset + 2}") if offset + 2 < total
                    else page["next_cursor"] is None)


def test_legacy_caps_survive_restart_reactions_and_ranked_pagination(client, db):
    store = NewsStore(db)
    qa = replace(raw("投资者互动：公司回应海外业务"), summary="董秘回复，持续关注行业变化。")
    quote = raw("半导体板块午盘走强")
    items = [qa, quote]
    store.add_many(items)
    for item in items:
        assert store.save_score(score(item.id, 90))
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_impact_caps_r9'")
    db.init()
    db.init()
    assert db.get_meta("news_impact_caps_r9") == "2"
    with db.connect() as conn:
        restored = {r["id"]: store.score_from_row(dict(r)) for r in conn.execute("SELECT * FROM news")}
        assert conn.execute("SELECT count(*) FROM news_impact_changes").fetchone()[0] == 4
        assert [r[0] for r in conn.execute("SELECT impact_score FROM news_score_history")] == [90, 90]
    assert restored[qa.id].breakdown.low_information_qa and restored[qa.id].impact_score == 55
    assert restored[quote.id].breakdown.quote_only and restored[quote.id].impact_score == 50
    assert [r["id"] for r in client.get("/v1/news").json()["items"]] == [quote.id, qa.id]
    assert len(client.get("/v1/news", params={"sort": "time"}).json()["items"]) == 2

    # Ten eligible reports force a high-scoring Q&A across the page boundary.
    for title in ("食品安全", "卫星发射", "医疗设备", "城市规划", "港口建设", "电网工程",
                  "文旅发展", "税制改革", "矿产勘查"):
        item = raw(title)
        assert store.add_many([item]) == (1, 0)
        store.save_score(score(item.id, 12))
    first = client.get("/v1/news", params={"limit": 10}).json()
    assert len(first["items"]) == 10 and qa.id not in {r["id"] for r in first["items"]}
    tail = client.get("/v1/news", params={"cursor": first["next_cursor"]}).json()
    assert [r["id"] for r in tail["items"]] == [qa.id] and tail["next_cursor"] is None


@pytest.mark.parametrize("ordinary_count", [0, 1, 9, 10, 12])
def test_ranked_pages_keep_all_low_information_qa_last(client, db, ordinary_count):
    store = NewsStore(db)
    published = utc_now() - timedelta(hours=1)
    titles = ("食品安全", "卫星发射", "医疗设备", "城市规划", "港口建设", "电网工程",
              "文旅发展", "税制改革", "矿产勘查", "粮食丰收", "银行信贷", "铁路运输")
    ordinary = [replace(raw(title), published_at=published) for title in titles[:ordinary_count]]
    # A high-impact, single-source community post competes once the first ten are filled.
    if ordinary:
        ordinary[-1] = replace(ordinary[-1], source_type="social", source_name="V2EX 投资社区")
    questions = [replace(raw(title), published_at=published) for title in ("海外业务展望", "客户服务时间", "招聘安排")]
    expired = replace(raw("去年利润分配"), published_at=published - timedelta(days=2))
    assert store.add_many([*ordinary, *questions, expired]) == (ordinary_count + 4, 0)
    for i, item in enumerate(ordinary):
        assert store.save_score(score(item.id, 90 if item.source_type == "social" else 30 - i))
    for item, impact in zip(questions, (45, 55, 55)):
        result = score(item.id, impact)
        assert store.save_score(replace(result, breakdown=replace(result.breakdown, low_information_qa=True)))
    assert store.save_score(score(expired.id, 95))

    media = [item.id for item in ordinary[:-1]]
    expected = media[:10] + [item.id for item in ordinary[-1:]] + media[10:]
    expected += sorted(item.id for item in questions[1:]) + [questions[0].id]
    for offset in range(0, len(expected) + 3, 3):
        rows, total = store.list_news(offset=offset, limit=3, instrument_id="NVDA.US")
        assert total == len(expected)
        page = client.get("/v1/news", params={"sort": "impact", "instrument_id": "NVDA.US",
                                              "cursor": offset, "limit": 3}).json()
        assert [item["id"] for item in page["items"]] == [row["id"] for row in rows] == expected[offset:offset + 3]
        assert (page["next_cursor"].endswith(f".{offset + 3}") if offset + 3 < total
                    else page["next_cursor"] is None)


def test_r11_migrates_scored_earnings_explanation_once(db):
    store = NewsStore(db)
    qa = replace(raw("格林生物：今年三季度营业收入及净利润下降的原因主要系受汇兑损益的影响"),
                 lang="zh", summary="有投资者在互动平台提问，原因是什么？公司回复称，三季度净利润下降主要系汇兑损益。")
    store.add_many([qa])
    store.save_score(score(qa.id, 87.5))
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_qa_caps_r11'")
    db.init()
    db.init()
    row = store.get_news(qa.id)
    assert db.get_meta("news_qa_caps_r11") == "1"
    assert row["impact_score"] == 55 and row["feed_tier"] == 2
    assert store.score_from_row(row).breakdown.low_information_qa
    with db.connect() as conn:
        assert conn.execute("SELECT impact_score FROM news_score_history").fetchall()[0][0] == 87.5
        assert [r[0] for r in conn.execute("SELECT after_score FROM news_impact_changes ORDER BY seq")] == [87.5, 55]


def test_r15_restores_forecasts_and_keeps_historical_explanation_in_last_tier(client, db):
    store = NewsStore(db)
    answers = ["受汇率变化影响，预计下季度净利润增长20%。",
               "预计受汇率变化影响，下季度净利润增长20%。",
               "上季度净利润下降20%，主要受汇率波动影响。", "上季度营收下降10%，是汇率波动所致。"]
    items = [replace(raw(title), lang="zh", summary="公司表示，" + answer)
             for title, answer in zip(("出口业务董秘回复", "电子制造董秘回复", "食品企业董秘回复", "铁路运输董秘回复"), answers)]
    assert store.add_many(items) == (4, 0)
    for item in items:
        store.save_score(score(item.id, 85))
    with db.connect() as conn:
        # The second reply was capped by R11. Its archived score predates the migration.
        for item in items[1:3]:
            conn.execute("""UPDATE news SET impact_score=55,score_breakdown_json=json_set(
                score_breakdown_json,'$.low_information_qa',1) WHERE id=?""", (item.id,))
        conn.execute("DELETE FROM meta WHERE key='news_qa_caps_r15'")
    db.init()
    db.init()
    assert db.get_meta("news_qa_caps_r15") == "1"
    for item, expected in zip(items, [(85, 0, False), (85, 0, False), (55, 2, True), (55, 2, True)]):
        row = store.get_news(item.id)
        assert (row["impact_score"], row["feed_tier"], store.score_from_row(row).breakdown.low_information_qa) == expected
    page = client.get("/v1/news").json()["items"]
    assert {r["id"] for r in page[-2:]} == {item.id for item in items[2:]}


def test_r15_recomputes_guidance_originally_scored_with_cap(db):
    from stocknews_scoring.weights import impact_score

    store = NewsStore(db)
    item = replace(raw("董秘回复"), summary="公司表示，预计受汇率影响，下季度净利润增长20%。")
    store.add_many([item])
    capped = score(item.id, 55)
    store.save_score(replace(capped, breakdown=replace(capped.breakdown, low_information_qa=True)))
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_qa_caps_r15'")
    db.init()
    row = store.get_news(item.id)
    assert row["impact_score"] == impact_score(capped.breakdown, has_instruments=True) > 55
    assert row["feed_tier"] == 0


def test_sparse_impact_scope_keeps_legacy_community_post_in_timeline(client: TestClient, db: Database) -> None:
    store = NewsStore(db)
    post = replace(raw("Tesla is discussing a change of battery supplier", hours_ago=0.1), source_type="social",
                   source_name="Reddit r/stocks")
    report = raw("Intel appoints chief legal officer")
    store.add_many([post, report])
    store.save_score(score(post.id, 100, rumor=True))
    store.save_score(score(report.id, 60))
    with db.connect() as conn:
        conn.execute("UPDATE news SET source_type='media' WHERE id=?", (post.id,))
    params = {"instrument_id": "NVDA.US", "market": "US", "watchlist_only": True, "limit": 1}
    ranked = client.get("/v1/news", params=params).json()
    assert [item["id"] for item in ranked["items"]] == [report.id]
    assert ranked["next_cursor"].endswith(".1")
    tail = client.get("/v1/news", params={**params, "cursor": ranked["next_cursor"]}).json()
    assert [item["id"] for item in tail["items"]] == [post.id]
    assert tail["next_cursor"] is None
    assert [item["id"] for item in client.get("/v1/news", params={**params, "min_impact": 80}).json()["items"]] == [post.id]
    timed = client.get("/v1/news", params={**params, "sort": "time"}).json()
    assert [item["id"] for item in timed["items"]] == [post.id]
    assert timed["next_cursor"] == "1"
    following = client.get("/v1/news", params={**params, "sort": "time", "cursor": timed["next_cursor"]}).json()
    assert [item["id"] for item in following["items"]] == [report.id]
    assert following["next_cursor"] is None
    assert client.get(f"/v1/news/{post.id}").json()["source_type"] == "social"
