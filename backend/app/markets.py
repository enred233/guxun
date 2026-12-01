from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from stocknews_scoring.daily_prices import MARKET_ZONES
from stocknews_scoring.event_study import CLOSE_HOURS, sessions_2026

from .eastmoney import akshare_spacing
from .timeutil import isoformat, utc_now

if TYPE_CHECKING:
    from .db import Database

EXCHANGES = {"A": "XSHG", "HK": "XHKG", "US": "XNYS"}


def refresh_a_trade_calendar(db: Database, year: int | None = None) -> bool:
    import akshare as ak

    year = year or utc_now().year
    if db.get_meta(f"a_trade_calendar_{year}"):
        return False
    calendar_function = getattr(ak, "calendar_trade_date_hist_sina", None) or ak.tool_trade_date_hist_sina
    akshare_spacing.wait()
    frame = calendar_function()
    column = "trade_date" if "trade_date" in frame.columns else frame.columns[0]
    days = sorted({value.strftime("%Y-%m-%d") if hasattr(value, "strftime") else str(value)[:10] for value in frame[column]})
    db.set_meta(f"a_trade_calendar_{year}", json.dumps(days))
    return True


@lru_cache(maxsize=12)
def exchange_closes(market: str, year: int) -> dict[date, datetime]:
    if year == 2026:
        closes = sessions_2026(market)
    else:
        import exchange_calendars

        calendar = exchange_calendars.get_calendar(EXCHANGES[market], start=date(year, 1, 1), end=date(year, 12, 31))
        zone = ZoneInfo(MARKET_ZONES[market])
        closes = [stamp.to_pydatetime().astimezone(zone) for stamp in calendar.closes]
    return {close.date(): close for close in closes}


def _sessions(market: str, day: date, a_days: set[str] | None) -> list[tuple[time, time]]:
    if day.weekday() >= 5:
        return []
    if market == "A" and a_days is not None:
        if day.isoformat() not in a_days:
            return []
        close = time(15)
    else:
        try:
            scheduled = exchange_closes(market, day.year).get(day)
        except ValueError:  # Calendar coverage for the new year may not be available yet.
            close = time(CLOSE_HOURS[market])
        else:
            if scheduled is None:
                return []
            close = scheduled.time()
    if market == "US":
        return [(time(9, 30), close)]
    lunch = time(11, 30) if market == "A" else time(12)
    sessions = [(time(9, 30), min(lunch, close))]
    if close > time(13):
        sessions.append((time(13), close))
    return sessions


def market_status(market: str, now: datetime, holidays: set[str] | None = None) -> tuple[str, str, str]:
    zone_name = MARKET_ZONES[market]
    local = now.astimezone(ZoneInfo(zone_name))
    sessions = _sessions(market, local.date(), holidays)
    current = local.time()
    if any(start <= current < end for start, end in sessions):
        status = "open"
    elif not sessions and local.weekday() < 5:
        status = "holiday"
    elif market == "US" and sessions and time(4) <= current < sessions[0][0]:
        status = "pre"
    elif market == "US" and sessions and sessions[-1][1] <= current < time(20):
        status = "post"
    else:
        status = "closed"
    return status, zone_name, isoformat(now) or ""


def regular_trade(market: str, traded: datetime, a_days: set[str] | None) -> bool:
    local = traded.astimezone(ZoneInfo(MARKET_ZONES[market]))
    sessions = _sessions(market, local.date(), a_days)
    current = local.time()
    if not sessions:
        return False
    close = sessions[-1][1]
    if market == "A":
        if current in (time(9, 25), close):
            return True
        if current >= time(14, 57):
            return False
    if market == "HK" and (current == close or time(9, 20) <= current <= time(9, 22)
                           or close.replace(minute=8) <= current <= close.replace(minute=10)):
        return True
    return any(start <= current < end for start, end in sessions)


def latest_opened_session(market: str, now: datetime) -> date:
    local = now.astimezone(ZoneInfo(MARKET_ZONES[market]))
    day = local.date()
    while True:
        sessions = _sessions(market, day, None)
        if sessions and (day < local.date() or local.time() >= sessions[0][0]):
            return day
        day -= timedelta(days=1)


def a_trade_days(db: Database, year: int) -> set[str] | None:
    cached = db.get_meta(f"a_trade_calendar_{year}")
    return set(json.loads(cached)) if cached else None


def quote_cutoff(market: str, now: datetime, a_days: set[str] | None, extra_seconds: int = 0) -> datetime:
    """Oldest timestamp within 15 (+ known feed delay) regular trading minutes of now, including across breaks."""
    zone = ZoneInfo(MARKET_ZONES[market])
    local = now.astimezone(zone)
    day = local.date()
    remaining = timedelta(minutes=15, seconds=max(0, extra_seconds))
    while True:
        for start, end in reversed(_sessions(market, day, a_days if day.year == local.year else None)):
            opened = datetime.combine(day, start, zone)
            closed = min(local, datetime.combine(day, end, zone))
            elapsed = max(timedelta(), closed - opened)
            if elapsed > remaining:
                return closed - remaining
            remaining -= elapsed
        day -= timedelta(days=1)


def get_market_status(db: Database, now: datetime | None = None) -> list[dict[str, str]]:
    now = now or utc_now()
    holidays = a_trade_days(db, now.astimezone(ZoneInfo(MARKET_ZONES["A"])).year)
    result = []
    for market in ("A", "HK", "US"):
        status, zone_name, as_of = market_status(market, now, holidays)
        result.append({"market": market, "status": status, "timezone": zone_name, "as_of": as_of})
    return result
