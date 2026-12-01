from datetime import datetime, time, timedelta
from math import isfinite
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from .daily_closes import market_sessions
from .history import HistoryService
from .indices import INDEX_BY_ID
from .market_mood import MarketMoodService, _index_signal
from .markets import a_trade_days, market_status
from .news_store import NewsStore
from .timeutil import isoformat, parse_datetime, utc_now

BEIJING = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
US_INDICES = {"DJI.US": "道指", "SPX.US": "标普500", "IXIC.US": "纳指"}


class DigestService:
    def __init__(self, news: NewsStore, history: HistoryService, mood: MarketMoodService):
        self.news = news
        self.history = history
        self.mood = mood
        self.cache = {}
        self.locks = {kind: Lock() for kind in ("morning", "close")}

    def _us_closes(self, release: datetime) -> list[dict]:
        day = release.astimezone(NEW_YORK).date()
        sessions = market_sessions("US", day - timedelta(days=14), day)
        dates = [s.date() for s in sessions if s <= release][-2:]
        markets = []
        for key, label in US_INDICES.items():
            change = None
            if len(dates) == 2:
                bars = self.history.get_history(INDEX_BY_ID[key], "1m")["points"]
                prices = {parse_datetime(bar["t"]).astimezone(NEW_YORK).date(): bar["p"] for bar in bars}
                before, close = (prices.get(d) for d in dates)
                if before and close and 0 < before and 0 < close and isfinite(before) and isfinite(close):
                    change = round((close / before - 1) * 100, 4)
            markets.append({"market": "US", "label": label, "change_pct": change})
        return markets

    def get(self, kind: str) -> dict | None:
        now = utc_now()
        local = now.astimezone(BEIJING)
        day = local.date()
        release = datetime.combine(day, time(8, 30) if kind == "morning" else time(15), BEIJING)
        if local < release or day.weekday() >= 5:
            return None
        with self.locks[kind]:
            cached = self.cache.get(kind)
            if cached and cached[0] == day and monotonic() < cached[1]:
                return cached[2]
            if market_status("A", now, a_trade_days(self.news.db, day.year))[0] == "holiday":
                return None
            start = (datetime.combine(day - timedelta(days=1), time(15), BEIJING) if kind == "morning"
                     else datetime.combine(day, time.min, BEIJING))
            with self.news.db.connect() as conn:
                rows = conn.execute("""SELECT * FROM news WHERE scored_at IS NOT NULL
                    AND rtrim(published_at,'Z') BETWEEN ? AND ?
                    ORDER BY impact_score DESC,rtrim(published_at,'Z') DESC,id LIMIT 5""",
                                    (isoformat(start).rstrip("Z"), isoformat(now).rstrip("Z"))).fetchall()
            items = [{"news_id": item["id"], **{key: item[key] for key in (
                "title", "signal", "impact_score", "is_rumor", "rumor_status",
            )}} for item in self.news.serialize_many([dict(row) for row in rows])]
            if kind == "morning":
                markets = self._us_closes(release)
                _, trend = _index_signal(markets)
                headline = f"隔夜有{len(items)}条重点消息，{trend}" if items else f"隔夜暂无已评分消息，{trend}"
            else:
                mood = self.mood.for_window(start, now)
                markets = mood["markets"]
                _, trend = _index_signal(markets)
                headline = f"今日市场情绪{mood['mood']}，{trend}"
            result = {"kind": kind, "as_of": isoformat(now), "headline": headline, "markets": markets, "items": items}
            self.cache[kind] = (day, monotonic() + 300, result)
            return result
