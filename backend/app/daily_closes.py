from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Set
from datetime import date, datetime, time as local_time, timedelta
from math import isfinite
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from stocknews_scoring.daily_prices import MARKET_ZONES
from stocknews_scoring.event_study import CLOSE_HOURS

from .db import Database
from .history import KLINE_URL
from .markets import exchange_closes
from .quotes import tencent_code, yahoo_symbol
from .timeutil import isoformat, utc_now

logger = logging.getLogger(__name__)
LOOKBACK_DAYS = 21
PUBLISHING_DELAY = timedelta(minutes=35)
CHECK_INTERVAL = timedelta(minutes=30)
SOURCES = {"A": "tencent_daily_closes", "HK": "tencent_daily_closes", "US": "yahoo_daily_closes"}
BENCHMARK_TARGETS = {
    "A": ({"id": "CSI300", "market": "A", "currency": "CNY", "tencent_code": "sh000300"},),
    "HK": ({"id": "HSI", "market": "HK", "currency": "HKD", "tencent_code": "hkHSI"},),
    "US": tuple({"id": f"{ticker}.US", "market": "US", "currency": "USD", "yahoo_code": ticker}
                for ticker in ("SPY", "QQQ")),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_closes (
    instrument_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    close REAL NOT NULL CHECK (close > 0),
    currency TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (instrument_id, trade_date)
);
CREATE TABLE IF NOT EXISTS daily_close_checks (
    instrument_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL,
    attempts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_daily_closes_market_date ON daily_closes(market, trade_date);
"""


def cached_a_trade_dates(conn: sqlite3.Connection) -> set[date]:
    rows = conn.execute("SELECT value FROM meta WHERE key GLOB 'a_trade_calendar_[0-9][0-9][0-9][0-9]'")
    return {date.fromisoformat(day) for row in rows for day in json.loads(row[0])}


def market_sessions(market: str, start: date, end: date, *, a_trade_dates: Set[date] = frozenset()) -> list[datetime]:
    """Return exchange session closes in the inclusive local-date range."""
    zone = ZoneInfo(MARKET_ZONES[market])
    sessions = []
    for year in range(start.year, end.year + 1):
        first, last = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
        if year != 2026 and market == "A" and any(day.year == year for day in a_trade_dates):
            sessions.extend(datetime.combine(day, local_time(CLOSE_HOURS["A"]), zone)
                            for day in sorted(a_trade_dates) if first <= day <= last)
        else:
            sessions.extend(close for day, close in exchange_closes(market, year).items() if first <= day <= last)
    return sessions


def _daily_bars(client: httpx.Client, instrument: dict, start: date, end: date, attempt: int) -> dict[str, float]:
    market = instrument["market"]
    if market == "US":
        host = "query1" if attempt == 0 else "query2"
        symbol = quote(yahoo_symbol(instrument).replace(".", "-"), safe="")
        response = client.get(
            f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"range": "1mo", "interval": "1d"},
        )
        if response.status_code == 404:
            return {}
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        zone = ZoneInfo(MARKET_ZONES[market])
        days = (datetime.fromtimestamp(stamp, zone).date().isoformat() for stamp in result.get("timestamp", []))
        closes = result["indicators"]["quote"][0]["close"]
        observations = zip(days, closes, strict=True)
    else:
        code = tencent_code(instrument)
        response = client.get(KLINE_URL, params={"param": f"{code},day,,,{LOOKBACK_DAYS},"})
        response.raise_for_status()
        payload = response.json()
        if payload["code"] != 0:
            raise ValueError("Tencent returned an error status")
        node = (payload.get("data") or {}).get(code) or {}
        observations = ((bar[0], bar[2]) for bar in node.get("day", []) if len(bar) >= 3)

    bars = {}
    for day, value in observations:
        if value in (None, "", "-"):
            continue
        if start <= date.fromisoformat(day) <= end:
            close = float(value)
            if isfinite(close) and close > 0:
                bars[day] = close
    return bars


class _DailySourceCooling(Exception):
    pass


class _DailySource:
    def __init__(self, db: Database, name: str):
        self.db = db
        self.name = name
        self.lock = threading.Lock()

    def fetch(self, client: httpx.Client, instrument: dict, start: date, end: date) -> dict[str, float] | None:
        """Retry a transient failure once, subject to the shared source circuit."""
        with self.lock:
            for attempt in range(2):
                if not self.db.begin_source_attempt(self.name):
                    raise _DailySourceCooling
                try:
                    bars = _daily_bars(client, instrument, start, end, attempt)
                except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
                    rate_limited = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
                    self.db.record_source_error(self.name, exc, retry_after=1800 if rate_limited else 0)
                    logger.warning("%s failed for %s (%s)", self.name, instrument["id"], type(exc).__name__)
                    if rate_limited:
                        raise _DailySourceCooling from exc
                    if attempt == 0:
                        time.sleep(1)
                    continue
                self.db.record_source_success(self.name)
                return bars
            return None


class DailyCloseCollector:
    def __init__(self, db: Database):
        self.db = db
        self._sources = {name: _DailySource(db, name) for name in set(SOURCES.values())}
        with db.connect() as conn:
            conn.executescript(SCHEMA)

    def register(self, scheduler) -> None:
        for market in MARKET_ZONES:
            scheduler.add_job(
                self.run_market, "interval", minutes=CHECK_INTERVAL.total_seconds() / 60, args=(market,),
                id=f"daily-closes-{market}", max_instances=1, coalesce=True, next_run_time=utc_now(),
            )

    def _targets(self, market: str, now: datetime, day: date) -> list[dict]:
        cutoff = isoformat(now - timedelta(days=LOOKBACK_DAYS))
        with self.db.connect() as conn:
            rows = conn.execute(
                """WITH targets(id) AS (
                    SELECT instrument_id FROM watchlist
                    UNION SELECT hint.value FROM news n
                        JOIN json_each(n.instrument_hints_json) hint WHERE n.published_at >= ?
                    UNION SELECT json_extract(ref.value, '$.instrument_id') FROM news n
                        JOIN json_each(n.instruments_json) ref WHERE n.published_at >= ?
                    UNION SELECT json_extract(ref.value, '$.instrument_id') FROM news_score_history s
                        JOIN json_each(s.instruments_json) ref WHERE s.published_at >= ?
                )
                SELECT i.* FROM targets JOIN instruments i ON i.id=targets.id
                WHERE i.market=? ORDER BY i.id""",
                (cutoff, cutoff, cutoff, market),
            ).fetchall()
            checked = {row[0] for row in conn.execute(
                """SELECT instrument_id FROM daily_closes WHERE market=? AND trade_date=?
                UNION SELECT instrument_id FROM daily_close_checks WHERE trade_date=? AND attempts>=3""",
                (market, day.isoformat(), day.isoformat()),
            )}
        instruments = {row["id"]: dict(row) for row in rows}
        instruments.update({item["id"]: item for item in BENCHMARK_TARGETS[market]})
        return [item for key, item in instruments.items() if key not in checked]

    def _save(self, instrument: dict, bars: dict[str, float], day: date, source: str, now: datetime) -> None:
        with self.db.connect() as conn:
            conn.executemany(
                """INSERT INTO daily_closes(instrument_id,trade_date,market,close,currency,source,fetched_at)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(instrument_id,trade_date) DO UPDATE SET
                    close=excluded.close,currency=excluded.currency,source=excluded.source,fetched_at=excluded.fetched_at
                WHERE excluded.fetched_at >= daily_closes.fetched_at""",
                [(instrument["id"], stamp, instrument["market"], close, instrument["currency"], source, isoformat(now))
                 for stamp, close in bars.items()],
            )
            if day.isoformat() not in bars:
                conn.execute(
                    """INSERT INTO daily_close_checks(instrument_id,trade_date,attempts) VALUES(?,?,1)
                    ON CONFLICT(instrument_id) DO UPDATE SET trade_date=excluded.trade_date,
                    attempts=CASE WHEN excluded.trade_date=daily_close_checks.trade_date THEN attempts+1 ELSE 1 END
                    WHERE excluded.trade_date>=daily_close_checks.trade_date""",
                    (instrument["id"], day.isoformat()),
                )

    def run_market(self, market: str, *, now: datetime | None = None) -> int:
        now = now or utc_now()
        local = now.astimezone(ZoneInfo(MARKET_ZONES[market]))
        start = local.date() - timedelta(days=LOOKBACK_DAYS)
        a_trade_dates = set()
        if market == "A" and local.year != 2026:
            with self.db.connect() as conn:
                a_trade_dates = cached_a_trade_dates(conn)
        try:
            sessions = market_sessions(market, start, local.date(), a_trade_dates=a_trade_dates)
        except ValueError:
            # Before the next calendar is published, the source's dated bars still
            # gate persistence. Holidays have no bar and are retried a bounded number of times.
            days = (start + timedelta(days=i) for i in range(LOOKBACK_DAYS + 1))
            sessions = [datetime.combine(day, local_time(CLOSE_HOURS[market]), local.tzinfo)
                        for day in days if day.weekday() < 5]
        completed = {stamp.date().isoformat() for stamp in sessions if stamp + PUBLISHING_DELAY <= now}
        if not completed:
            return 0
        day = date.fromisoformat(max(completed))
        targets = self._targets(market, now, day)
        if not targets:
            return 0
        source = self._sources[SOURCES[market]]
        collected = 0
        with httpx.Client(timeout=8, headers={"User-Agent": "Mozilla/5.0"}) as client:
            for instrument in targets:
                try:
                    bars = source.fetch(client, instrument, start, day)
                except _DailySourceCooling:
                    break
                if bars is None:
                    continue
                final = {stamp: close for stamp, close in bars.items() if stamp in completed}
                self._save(instrument, final, day, source.name, utc_now())
                collected += int(day.isoformat() in final)
        return collected
