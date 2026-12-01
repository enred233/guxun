from __future__ import annotations

import pytest
from stocknews_scoring import Scorer

from app import collectors
from app.news_store import NewsStore
from app.timeutil import utc_now


@pytest.mark.parametrize(("source", "title", "summary", "rumor"), [
    ("财联社电报", "据悉，腾讯拟收购某游戏工作室", "", True),
    ("财联社电报", "腾讯关注海外扩张机会", "据悉，腾讯正就某工作室展开收购谈判。", True),
    ("新浪全球快讯", "网传腾讯将裁员", "", True),
    ("新浪全球快讯", "傳聞：腾讯考虑停运一款游戏", "", True),
    ("新浪全球快讯", "知情人士称腾讯可能收购某工作室", "", True),
    ("新浪全球快讯", "腾讯股价下跌3%，据悉公司正考虑裁员", "", False),
    ("新浪全球快讯", "公司回应：网传大规模裁员不实", "", False),
    ("新浪全球快讯", "知情人士称公司已否认裁员传闻", "", True),
    (
        "新浪全球快讯", "据土耳其国防部消息，一架军用直升机坠毁。据悉，当地消防人员已赶赴现场。",
        "", False,
    ),
    ("财联社电报", "据腾讯公告，腾讯完成股份回购", "据悉，下一阶段规模仍待确定。", False),
    ("东方财富全球快讯", "据悉，腾讯拟收购某游戏工作室", "", False),
])
def test_flash_rumor_candidates_in_news_feed(db, client, source, title, summary, rumor, monkeypatch):
    published = utc_now()
    link = "https://example.com/flash/1"
    monkeypatch.setattr(collectors, "flash_rows", lambda _: [(title, summary, published, link)])
    [item] = collectors._flash_news(source)
    store = NewsStore(db)
    assert store.add_many([item]) == (1, 0)
    [result] = Scorer(llm="heuristic").score_batch(store.unscored())
    assert store.save_score(result)

    [entry] = client.get("/v1/news").json()["items"]
    assert (entry["id"], entry["source_name"], entry["source_type"], entry["source_url"]) == (
        item.id, source, "media", link,
    )
    assert entry["is_rumor"] is rumor
    assert entry["verification_status"] == ("unverified" if rumor else "news")
    if rumor:
        assert 0 < entry["credibility"] <= 40
        assert "待证实" in entry["reason"]
    else:
        assert entry["credibility"] is None
    assert client.get("/v1/news", params={"include_rumors": False}).json()["items"] == ([] if rumor else [entry])
