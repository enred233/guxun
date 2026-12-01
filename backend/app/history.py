from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .db import Database
from .markets import MARKET_ZONES
from .quotes import YAHOO_CHART_URL, QuoteService, tencent_code, yahoo_symbol
from .timeutil import parse_datetime

logger = logging.getLogger(__name__)
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
TENCENT_DAYS = {"5d": 5, "1m": 22, "6m": 130, "1y": 260}
YAHOO_WINDOWS = {
    "1d": ("1d", "5m"), "5d": ("5d", "15m"), "1m": ("1mo", "1d"),
    "6m": ("6mo", "1d"), "1y": ("1y", "1d"),
}
HISTORY_STALE_SECONDS = 24 * 60 * 60


def downsample(points: list, limit: int) -> list:
    if len(points) <= limit:
        return points
    return [points[i * (len(points) - 1) // (limit - 1)] for i in range(limit)]


def _point(t: datetime, price: Any, volume: Any = None) -> dict[str, Any] | None:
    try:
        return {"t": t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "p": float(price), "v": float(volume) if volume is not None else None}
    except (TypeError, ValueError):
        return None


def parse_tencent_minute(payload: dict[str, Any], code: str, zone_name: str) -> tuple[list[dict[str, Any]], float | None]:
    node = (payload.get("data") or {}).get(code) or {}
    data_node = node.get("data")
    if not isinstance(data_node, dict) or not data_node.get("date"):
        return [], None
    day = str(data_node["date"])
    rows = data_node.get("data") or []
    zone = ZoneInfo(zone_name)
    points = []
    for row in rows:
        fields = str(row).split()
        if len(fields) < 2:
            continue
        try:
            moment = datetime.strptime(day + fields[0], "%Y%m%d%H%M").replace(tzinfo=zone)
        except ValueError:
            continue
        point = _point(moment, fields[1], fields[2] if len(fields) > 2 else None)
        if point:
            points.append(point)
    prev_close = None
    qt = (node.get("qt") or {}).get(code) or []
    if len(qt) > 4:
        try:
            prev_close = float(qt[4])
        except (TypeError, ValueError):
            pass
    return downsample(points, 300), prev_close


def parse_tencent_kline(payload: dict[str, Any], code: str, count: int) -> tuple[list[dict[str, Any]], float | None]:
    node = (payload.get("data") or {}).get(code) or {}
    rows = node.get("qfqday") or node.get("day") or []
    points = []
    for row in rows[-count:]:
        if len(row) < 3:
            continue
        try:
            moment = datetime.strptime(row[0], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        point = _point(moment, row[2], row[5] if len(row) > 5 else None)
        if point:
            points.append(point)
    prev_close = float(rows[-count - 1][2]) if len(rows) > count else None
    return points, prev_close


def _on_session(instrument: dict, session: date, points: list[dict], prev_close: float | None):
    zone = ZoneInfo(MARKET_ZONES[instrument["market"]])
    current = []
    prior = None
    for p in points:
        day = parse_datetime(p["t"]).astimezone(zone).date()
        if day == session:
            current.append(p)
        elif day < session and (prior is None or p["t"] > prior["t"]):
            prior = p
    return current, prior["p"] if prior else prev_close


class HistoryService:
    def __init__(self, db: Database, quotes: QuoteService):
        self.db = db
        self.quotes = quotes
        self.client = quotes.client

    def _tencent(self, instrument: dict[str, Any], range_name: str) -> tuple[list[dict[str, Any]], float | None]:
        code = tencent_code(instrument)
        if range_name == "1d":
            response = self.client.get(MINUTE_URL, params={"code": code})
            response.raise_for_status()
            return parse_tencent_minute(response.json(), code, MARKET_ZONES[instrument["market"]])
        count = TENCENT_DAYS[range_name]
        response = self.client.get(KLINE_URL, params={"param": f"{code},day,,,{min(count + 1, 301)},qfq"})
        response.raise_for_status()
        return parse_tencent_kline(response.json(), code, count)

    def _yahoo(self, instrument: dict[str, Any], range_name: str, *, session: date | None = None) -> tuple[list[dict[str, Any]], float | None]:
        window, interval = YAHOO_WINDOWS[range_name]
        params = {"range": window, "interval": interval}
        if session is not None:
            start = datetime.combine(session, time.min, ZoneInfo(MARKET_ZONES[instrument["market"]]))
            params = {"period1": int(start.timestamp()), "period2": int((start + timedelta(days=1)).timestamp()),
                      "interval": interval}
        symbol = yahoo_symbol(instrument)
        if instrument["market"] == "US":
            symbol = symbol.replace(".", "-")
        response = self.client.get(
            YAHOO_CHART_URL.format(symbol=quote(symbol, safe="")),
            params=params, headers={"User-Agent": "Mozilla/5.0"},
        )
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        prices = (result.get("indicators", {}).get("quote") or [{}])[0]
        closes, volumes = prices.get("close") or [], prices.get("volume") or []
        points = []
        for index, timestamp in enumerate(timestamps):
            if index >= len(closes) or closes[index] is None:
                continue
            volume = volumes[index] if index < len(volumes) else None
            point = _point(datetime.fromtimestamp(timestamp, tz=timezone.utc), closes[index], volume)
            if point:
                points.append(point)
        return downsample(points, 300), result.get("meta", {}).get("chartPreviousClose")

    def cached_session(self, instrument: dict, session: date) -> tuple[list[dict], float | None]:
        chart = self.db.get_cached_history(f"{instrument['id']}:1d", 14 * HISTORY_STALE_SECONDS)
        return _on_session(instrument, session, chart["points"], chart["prev_close"]) if chart else ([], None)

    def get_session_history(self, instrument: dict, session: date) -> tuple[list[dict], float | None]:
        key = f"{instrument['id']}:1d"
        chart = self.get_history(instrument, "1d")
        points, prev_close = _on_session(instrument, session, chart["points"], chart["prev_close"])
        if points:
            return points, prev_close
        # A long market closure can outlast the history service's 24-hour stale window.
        if not chart["points"]:
            points, prev_close = self.cached_session(instrument, session)
            if points:
                return points, prev_close
        # Some providers return an empty current day over a holiday. Ask for the dated session.
        if not self.db.begin_source_attempt("yahoo_history"):
            return [], None
        try:
            points, prev_close = self._yahoo(instrument, "1d", session=session)
            points, prev_close = _on_session(instrument, session, points, prev_close)
        except Exception as exc:
            logger.warning("dated yahoo history failed for %s (%s)", instrument["id"], type(exc).__name__)
            self.db.record_source_error("yahoo_history", exc)
            return [], None
        if not points:
            self.db.record_source_error("yahoo_history")
            return [], None
        self.db.record_source_success("yahoo_history")
        self.db.cache_history(key, {**chart, "points": points, "prev_close": prev_close})
        return points, prev_close

    def get_history(self, instrument: dict[str, Any], range_name: str) -> dict[str, Any]:
        key = f"{instrument['id']}:{range_name}"
        cached = self.db.get_cached_history(key, 60)
        if cached:
            return cached
        points: list[dict[str, Any]] = []
        prev_close = None
        providers = [("yahoo_history", self._yahoo)]
        if instrument["market"] != "US":
            providers.insert(0, ("tencent_history", self._tencent))
        for source, fetch in providers:
            if not self.db.begin_source_attempt(source):
                continue
            try:
                points, prev_close = fetch(instrument, range_name)
            except Exception as exc:
                logger.warning("%s failed for %s (%s)", source, instrument["id"], type(exc).__name__)
                self.db.record_source_error(source, exc)
                continue
            if points:
                self.db.record_source_success(source)
                break
            self.db.record_source_error(source)
        else:
            stale = self.db.get_cached_history(key, HISTORY_STALE_SECONDS)
            if stale:
                return stale
        result = {
            "instrument_id": instrument["id"], "range": range_name, "prev_close": prev_close,
            "currency": instrument["currency"], "points": points[:300],
        }
        if points:
            self.db.cache_history(key, result)
        return result
