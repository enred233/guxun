from __future__ import annotations

import hashlib
from datetime import timedelta

from stocknews_scoring import RawNews

from app.db import Database
from app.news_store import NewsStore
from app.timeutil import utc_now


def test_watchlist_tagged_news_is_not_dropped_by_global_batch_cap(db: Database) -> None:
    now = utc_now()
    global_news = [
        RawNews(
            id=f"global-{index}", title=hashlib.sha1(str(index).encode()).hexdigest(), summary="",
            source_name="Global", published_at=now - timedelta(minutes=index),
        )
        for index in range(301)
    ]
    hk_news = RawNews(
        id="hk-watchlist", title="騰訊控股港股近期公告", summary="", source_name="Google News 港股",
        published_at=now - timedelta(days=2), instrument_hints=["00700.HK"],
    )

    added, _ = NewsStore(db).add_many([*global_news, hk_news])

    assert added == 300
    pending = NewsStore(db).unscored(400)
    assert any(item.id == "hk-watchlist" for item in pending)


def test_community_sources_have_bounded_admission_without_crowding_out_news(db: Database) -> None:
    now = utc_now()
    editorial = [
        RawNews(f"news-{index}", f"市场新闻 {index}", "", "Global", now - timedelta(minutes=index))
        for index in range(301)
    ]
    community = [
        RawNews(f"post-{index}", f"社区帖子 {index}", "", "讨论一", now - timedelta(days=1, minutes=index),
                source_type="social", source_url=f"https://example.com/discussion/{index}")
        for index in range(13)
    ]
    older = RawNews("older", "另一个社区的新帖", "", "讨论二", now - timedelta(days=2), source_type="social")
    store = NewsStore(db)
    assert store.add_many(editorial + community + [older]) == (300, 0)
    ids = {item.id for item in store.unscored(300)}
    assert ids.intersection(item.id for item in community) == {item.id for item in community[:12]}
    assert older.id in ids
    batch = store.unscored(24)
    assert len(batch) == 24
    assert sum(item.source_type == "social" for item in batch) == 6


def test_old_flash_mentions_and_material_events_lead_fresh_batch(db):
    now = utc_now()
    store = NewsStore(db)
    store.add_many([
        RawNews("alias", "港股盘前动态", "腾讯披露董事会日程", "新浪全球快讯", now - timedelta(hours=2)),
        RawNews("material", "甲公司签署重大合同", "", "财联社电报", now - timedelta(hours=1)),
        RawNews("general", "早间资讯", "", "东方财富全球快讯", now),
        RawNews("ordinary", "乙公司业绩预告", "", "媒体", now),
    ])
    assert [item.id for item in store.unscored(2)] == ["material", "alias"]
    with db.connect() as conn:
        # A fresh corroborating source can reopen a previously scored cluster.
        conn.execute("UPDATE news SET model_version='heuristic-v3' WHERE id='material'")
    assert [item.id for item in store.unscored(1)] == ["alias"]
    assert store.unscored(4)[-1].id == "material"
