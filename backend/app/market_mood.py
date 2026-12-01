from collections import Counter
from datetime import datetime, timedelta
from math import isfinite
from threading import Lock
from time import monotonic

from stocknews_scoring.sectors import matching_themes

from .indices import INDEX_BY_ID
from .news_store import NewsStore
from .quotes import QuoteService
from .timeutil import isoformat, parse_datetime, utc_now

INDICES = {"000001.SH": "上证", "HSI.HK": "恒指", "IXIC.US": "纳指"}
DIRECTION = {"利好": 1, "利空": -1, "观望": 0}


def _index_signal(markets: list[dict]) -> tuple[float | None, str]:
    available = [market for market in markets if market["change_pct"] is not None]
    if not available:
        return None, "指数行情暂无"
    changes = [market["change_pct"] for market in available]
    mean = sum(changes) / len(changes)
    score = max(-100.0, min(100.0, 50 * mean))
    if len(changes) == 1:
        trend = "上涨" if mean > 0 else "下跌" if mean < 0 else "持平"
        return score, available[0]["label"] + trend
    group = "三大指数" if len(changes) == 3 else "两项可用指数"
    if min(changes) > 0 or max(changes) < 0:
        trend = "普涨" if mean > 0 else "普跌"
    elif min(changes) == max(changes) == 0:
        trend = "持平"
    else:
        trend = "平均上涨" if mean > 0 else "平均下跌" if mean < 0 else "涨跌相抵"
    return score, group + trend


class MarketMoodService:
    def __init__(self, news: NewsStore, quotes: QuoteService):
        self.news = news
        self.quotes = quotes
        self._lock = Lock()
        self._expires = 0.0
        self._news_snapshot: tuple | None = None

    def get(self) -> dict:
        now = utc_now()
        with self._lock:
            if self._news_snapshot is None or monotonic() >= self._expires:
                self._news_snapshot = self._news_window(now - timedelta(days=1), now)
                self._expires = monotonic() + 60
            snapshot = self._news_snapshot
        return self._with_indices(*snapshot)

    def for_window(self, start: datetime, now: datetime) -> dict:
        return self._with_indices(*self._news_window(start, now))

    def _news_window(self, start: datetime, now: datetime) -> tuple:
        counts = Counter()
        sectors = Counter()
        ranked = []
        total = balance = 0.0
        with self.news.db.connect() as conn:
            rows = conn.execute("""SELECT * FROM news WHERE scored_at IS NOT NULL
                                AND rtrim(published_at,'Z') BETWEEN ? AND ? ORDER BY published_at DESC,id""",
                                (isoformat(start).rstrip("Z"), isoformat(now).rstrip("Z")))
            for row in rows:
                age_hours = (now - parse_datetime(row["published_at"])).total_seconds() / 3600
                weight = row["impact_score"] * 0.5 ** (age_hours / 12) * (0.5 if row["is_rumor"] else 1)
                total += weight
                balance += weight * DIRECTION[row["signal"]]
                if row["impact_score"] >= 60:
                    counts[row["signal"]] += 1
                    for theme in matching_themes(row["title_zh"] or row["title"]):
                        sectors[theme.name] += weight
                ranked.append((weight, row))

        news_score = 100 * balance / total if total else None
        hot = [name for name, _ in sectors.most_common(3)]
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        top = [{"news_id": item["id"], "title": item["title"], "signal": item["signal"],
                "impact_score": item["impact_score"]}
               for item in self.news.serialize_many([dict(row) for _, row in ranked[:3]])]
        if not ranked:
            news_text = "近24小时暂无已评分新闻"
        elif balance:
            news_text = "利好消息偏多" if balance > 0 else "利空消息偏多"
        else:
            news_text = "消息面中性"
        return ({"as_of": isoformat(now), "bullish": counts["利好"], "bearish": counts["利空"],
                 "neutral": counts["观望"], "top": top, "hot_sectors": hot}, news_score, news_text)

    def _with_indices(self, news: dict, news_score: float | None, news_text: str) -> dict:
        quotes = {q["instrument_id"]: q for q in self.quotes.get_quotes([INDEX_BY_ID[key] for key in INDICES])
                  if q["instrument_id"] in INDICES and not q.get("stale")
                  and q.get("change_pct") is not None and isfinite(q["change_pct"])}
        as_of = max((q["as_of"] for q in quotes.values() if q.get("as_of")), key=parse_datetime, default=news["as_of"])
        markets = [{"market": INDEX_BY_ID[key]["market"], "change_pct": quotes.get(key, {}).get("change_pct"), "label": label}
                   for key, label in INDICES.items()]
        index_score, index_text = _index_signal(markets)
        scores = [value for value in (news_score, index_score) if value is not None]
        score = round(sum(scores) / len(scores)) if scores else 0
        mood = "偏多" if score >= 15 else "偏空" if score <= -15 else "中性"
        joiner = "，但" if index_score is not None and (news_score or 0) * index_score < 0 else "，"
        return {**news, "as_of": as_of, "score": score, "mood": mood, "headline": news_text + joiner + index_text, "markets": markets}
