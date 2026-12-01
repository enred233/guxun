"""Historical closes for the SQLite event study, with a local range cache."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .backtest import _valid_close

logger = logging.getLogger(__name__)

MARKET_ZONES = {"A": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "US": "America/New_York"}
BENCHMARKS = {"A": "CSI300", "HK": "HSI", "US": "SPY"}
BENCHMARK_SYMBOLS = {"CSI300": "1.000300", "HSI": "^HSI", "SPY": "SPY", "QQQ": "QQQ"}


class SQLiteDailyPrices:
    """Read the application's as-quoted daily closing prices without network access."""

    def __init__(self, database: Path):
        self.uri = database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(self.uri, uri=True)) as conn:
            self.available = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_closes'"
            ).fetchone() is not None

    def closes(self, key: str, market: str, start: date, end: date) -> tuple[dict[str, float | None], str | None]:
        if not self.available or start >= end:
            return {}, None
        instrument_id = f"{key}.US" if key in {"SPY", "QQQ"} else key
        with closing(sqlite3.connect(self.uri, uri=True)) as conn:
            rows = conn.execute(
                """SELECT trade_date, close, source FROM daily_closes
                WHERE instrument_id=? AND market=? AND trade_date>=? AND trade_date<? ORDER BY trade_date""",
                (instrument_id, market, start.isoformat(), end.isoformat()),
            ).fetchall()
        sources = ", ".join(sorted({source for _, _, source in rows}))
        return {day: close for day, close, _ in rows}, sources or None


def instrument_symbol(instrument_id: str) -> str:
    symbol, venue = instrument_id.rsplit(".", 1)
    if venue == "HK":
        return f"{int(symbol):04d}.HK"
    if venue == "US":
        return symbol.replace(".", "-")
    return f"{symbol}.{('SS' if venue == 'SH' else venue)}"


def _yahoo(payload: dict, zone: ZoneInfo, *, index: bool) -> dict[str, float | None]:
    result = payload["chart"]["result"][0]
    indicators = result["indicators"]
    # Avoid mixing adjusted and unadjusted observations within a security.
    closes = indicators["quote"][0]["close"] if index else indicators["adjclose"][0]["adjclose"]
    return {
        datetime.fromtimestamp(stamp, zone).date().isoformat(): value if _valid_close(value) else None
        for stamp, value in zip(result["timestamp"], closes, strict=True)
    }


def _eastmoney(payload: dict) -> dict[str, float | None]:
    result = {}
    for bar in payload["data"]["klines"]:
        day, _, raw_close = bar.split(",")
        close = float(raw_close) if raw_close not in {"", "-"} else None
        result[day] = close if _valid_close(close) else None
    return result


def _tencent(payload: dict) -> dict[str, float | None]:
    result = {}
    for bar in payload["data"]["sh000300"]["day"]:
        close = float(bar[2])
        result[bar[0]] = close if _valid_close(close) else None
    return result


class DailyPrices:
    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self.cache.mkdir(parents=True, exist_ok=True)

    def closes(self, key: str, market: str, start: date, end: date) -> tuple[dict[str, float | None], str | None]:
        """Return available local-date closes in [start, end). End excludes partial sessions."""
        if start >= end:
            return {}, None
        zone = ZoneInfo(MARKET_ZONES[market])
        cache_id = hashlib.sha256(f"2:{market}:{key}:{start}:{end}".encode()).hexdigest()[:16]
        cache_path = self.cache / f"{cache_id}.json"
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            closes = cached["closes"]
            if isinstance(closes, dict) and any(_valid_close(value) for value in closes.values()):
                return closes, cached["source"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

        if key == "CSI300":
            symbol = BENCHMARK_SYMBOLS[key]
            last_day = end - timedelta(days=1)
            eastmoney = "https://push2his.eastmoney.com/api/qt/stock/kline/get?" + urlencode({
                "secid": symbol, "klt": "101", "fqt": "0", "fields1": "f1", "fields2": "f51,f52,f53",
                "beg": start.strftime("%Y%m%d"), "end": last_day.strftime("%Y%m%d"),
            })
            tencent = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?" + urlencode({
                "param": f"sh000300,day,{start},{last_day},{(end - start).days},qfq",
            })
            sources = (("Eastmoney", eastmoney), ("Tencent Finance", tencent), ("Eastmoney", eastmoney))
        else:
            symbol = BENCHMARK_SYMBOLS[key] if key in BENCHMARK_SYMBOLS else instrument_symbol(key)
            query = urlencode({
                "period1": int(datetime.combine(start, time.min, zone).timestamp()),
                "period2": int(datetime.combine(end, time.min, zone).timestamp()),
                "interval": "1d", "includeAdjustedClose": "true",
            })
            chart_path = f"/v8/finance/chart/{quote(symbol, safe='')}?{query}"
            sources = tuple(("Yahoo Finance", f"https://{host}.finance.yahoo.com{chart_path}")
                            for host in ("query1", "query2", "query1"))

        for attempt, (origin, url) in enumerate(sources, 1):
            try:
                request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urlopen(request, timeout=10) as response:
                    payload = json.load(response)
                if origin == "Eastmoney":
                    prices = _eastmoney(payload)
                elif origin == "Tencent Finance":
                    prices = _tencent(payload)
                else:
                    prices = _yahoo(payload, zone, index=key == "HSI")
                closes = {day: close for day, close in prices.items() if start.isoformat() <= day < end.isoformat()}
                if not any(_valid_close(close) for close in closes.values()):
                    raise ValueError("no daily closes in requested range")
                break
            except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
                logger.warning("%s %s attempt %d/%d failed: %s", origin, symbol, attempt, len(sources), exc)
                if attempt == len(sources):
                    return {}, None
                sleep(2 ** (attempt - 1))

        record = {
            "source": origin, "symbol": symbol, "start": str(start), "end_exclusive": str(end),
            "fetched_at": datetime.now(timezone.utc).isoformat(), "closes": closes,
        }
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.cache, delete=False) as temporary:
            json.dump(record, temporary, allow_nan=False)
        Path(temporary.name).replace(cache_path)
        return closes, origin
