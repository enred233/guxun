from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from stocknews_scoring import RawNews, Scorer

from app import market_mood
from app.timeutil import isoformat


@pytest.fixture
def mood(client, monkeypatch):
    now = datetime(2026, 11, 24, 9, tzinfo=timezone.utc)
    clock = [100.0]
    quotes = Mock(return_value=[
        {"instrument_id": "000001.SH", "change_pct": -1.6},
        {"instrument_id": "HSI.HK", "change_pct": 2.1, "stale": True},
    ])
    monkeypatch.setattr(market_mood, "utc_now", lambda: now)
    monkeypatch.setattr(market_mood, "monotonic", lambda: clock[0])
    monkeypatch.setattr(client.app.state.quotes, "get_quotes", quotes)

    def add(key, title, direction, impact=80, hours=0, rumor=False):
        raw = RawNews(key, title, "", "媒体", now - timedelta(hours=hours))
        store = client.app.state.news
        store.add_many([raw])
        result, = Scorer(llm="heuristic").score_batch([raw])
        store.save_score(replace(result, signal=direction, impact_score=impact, is_rumor=rumor))

    def get():
        response = client.get("/v1/market-mood")
        assert response.status_code == 200
        return response.json()

    return add, get, clock, quotes


def test_empty_then_all_bullish_after_cache_expires(mood):
    add, get, clock, quotes = mood
    empty = get()
    assert (empty["mood"], empty["score"], empty["bullish"], empty["top"], empty["hot_sectors"]) == ("偏空", -80, 0, [], [])
    assert empty["headline"] == "近24小时暂无已评分新闻，上证下跌"
    assert [m["change_pct"] for m in empty["markets"]] == [-1.6, None, None]
    add("chip", "半导体行业扩产", "利好")
    add("other", "季度数据发布", "利好", impact=59)
    add("expired", "海外市场波动", "利空", hours=25)
    clock[0] += 59
    assert get() == empty
    clock[0] += 1
    positive = get()
    assert (positive["score"], positive["mood"], positive["bullish"], positive["bearish"]) == (10, "中性", 1, 0)
    assert positive["headline"] == "利好消息偏多，但上证下跌"
    assert [n["news_id"] for n in positive["top"]] == ["chip", "other"]
    assert len(positive["headline"]) <= 30 and len(positive["hot_sectors"]) <= 3
    assert quotes.call_count == 3


def test_market_mood_as_of_tracks_contributing_quote(client, db, monkeypatch):
    now = datetime(2026, 11, 25, 2, 0, 4, 999000, tzinfo=timezone.utc)
    monkeypatch.setattr(market_mood, "utc_now", lambda: now)
    monkeypatch.setattr(market_mood, "monotonic", lambda: 100.0)
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    for change in (1.5, -1.5):
        traded = now - timedelta(seconds=2)
        db.cache_quote({"instrument_id": "000001.SH", "as_of": isoformat(traded), "last": 3000,
                        "change_pct": change, "source": "tencent"})
        db.cache_quote({"instrument_id": "HSI.HK", "as_of": isoformat(traded - timedelta(seconds=8)),
                        "last": 19000, "change_pct": change, "source": "tencent"})
        db.cache_quote({"instrument_id": "IXIC.US", "as_of": isoformat(now),
                        "last": 17000, "change_pct": 3, "source": "tencent", "stale": True})
        response = client.get("/v1/market-mood")
        assert response.status_code == 200
        mood = response.json()
        assert (mood["score"], mood["markets"][0]["change_pct"]) == (50 * change, change)
        assert mood["as_of"] == isoformat(traded)
        now += timedelta(seconds=20)


@pytest.mark.parametrize("hours,rumor,score", [(0, False, 0), (12, False, 25), (0, True, 25)])
def test_mixed_signals_time_decay_and_half_weight_rumors(mood, hours, rumor, score):
    add, get, _, quotes = mood
    quotes.return_value = []
    add("up", "晶圆厂获重大订单", "利好")
    add("down", "海外钢企产线关停", "利空", hours=hours, rumor=rumor)
    add("flat", "交易所更新日程", "观望", impact=40)
    data = get()
    assert (data["score"], data["bullish"], data["bearish"], data["neutral"]) == (score, 1, 1, 0)
    assert data["mood"] == ("中性" if score == 0 else "偏多")
    assert data["headline"].endswith("指数行情暂无")


def test_bullish_news_count_with_three_falling_indices(mood, db):
    _, get, _, quotes = mood
    quotes.return_value = [{"instrument_id": key, "change_pct": pct}
                           for key, pct in zip(market_mood.INDICES, [-1.5, -1.75, -2.0])]
    with db.connect() as conn:
        for signal, count, hours in (("利好", 43, 9), ("利空", 24, 0)):
            published = isoformat(market_mood.utc_now() - timedelta(hours=hours))
            conn.executemany("""INSERT INTO news(id,title,title_norm,source_name,source_type,published_at,
                created_at,scored_at,signal,impact_score) VALUES(?,?,?,'媒体','media',?,?,?,?,80)""",
                [(f"{signal}{n}", "公司发布季报", "公司发布季报", published, published, published, signal) for n in range(count)])
    data = get()
    assert (data["bullish"], data["bearish"]) == (43, 24)
    assert (data["score"], data["mood"]) == (-42, "偏空")
    assert data["headline"] == "利好消息偏多，但三大指数普跌"


@pytest.mark.parametrize(("moves", "score", "headline"), [
    ([3, 4, 6], 100, "三大指数普涨"), ([-3, -4, -6], -100, "三大指数普跌"),
    ([4, -1, None], 75, "两项可用指数平均上涨"), ([1, -1, 0], 0, "三大指数涨跌相抵"),
    ([0, 0, 0], 0, "三大指数持平"), ([None, None, None], 0, "指数行情暂无"),
])
def test_index_signal_without_news_uses_only_available_quotes(mood, moves, score, headline):
    _, get, _, quotes = mood
    quotes.return_value = [{"instrument_id": key, "change_pct": move} for key, move in zip(market_mood.INDICES, moves)]
    data = get()
    assert data["score"] == score
    assert data["headline"] == "近24小时暂无已评分新闻，" + headline
