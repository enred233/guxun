from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Settings, get_settings
from .db import Database
from .eastmoney import akshare_spacing
from .markets import MARKET_ZONES, a_trade_days, market_status, quote_cutoff, regular_trade
from .timeutil import isoformat, parse_datetime, utc_now

logger = logging.getLogger(__name__)
TENCENT_URL = "https://qt.gtimg.cn/q="
SINA_URL = "https://hq.sinajs.cn/list="
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
EASTMONEY_URL = "https://push2.eastmoney.com/api/qt/stock/get"
FINNHUB_QUOTE_URL = "https://finnhub.io/api/v1/quote"
DELAY_SECONDS = {"A": 5, "HK": 900, "US": 15}
BATCH_SIZE = 80
SINA_LINE = re.compile(r'var\s+hq_str_((?:sh|sz|bj)\d{6}|rt_hk\d{5})="([^"\r\n]*)";')


class _SpacingBusy(Exception):
    """No request was sent to Eastmoney."""


def tencent_code(instrument: dict[str, Any]) -> str:
    if instrument.get("tencent_code"):
        return instrument["tencent_code"]
    market, symbol = instrument["market"], instrument["symbol"]
    if market == "A":
        return {"SH": "sh", "SZ": "sz", "BJ": "bj"}[instrument["id"].rsplit(".", 1)[1]] + symbol
    if market == "HK":
        return "hk" + symbol
    return "us" + symbol


def supports_sina(instrument: dict[str, Any]) -> bool:
    return (instrument["market"] in {"A", "HK"} and not instrument.get("is_index")
            and instrument.get("instrument_type") != "index")


def yahoo_symbol(instrument: dict[str, Any]) -> str:
    if instrument.get("yahoo_code"):
        return instrument["yahoo_code"]
    if instrument["market"] == "A":
        return instrument["symbol"] + (".SS" if instrument["id"].endswith(".SH") else ".SZ" if instrument["id"].endswith(".SZ") else ".BJ")
    if instrument["market"] == "HK":
        return instrument["symbol"].lstrip("0").zfill(4) + ".HK"
    return instrument["symbol"].replace(".", "-")


def _finite_number(raw: Any) -> float | None:
    try:
        number = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _number(fields: list[str], index: int) -> float | None:
    return _finite_number(fields[index]) if index < len(fields) else None


def _price(raw: Any, scale: int = 1) -> float | None:
    value = _finite_number(raw)
    return value / scale if value is not None and value > 0 else None


def _usable_quote(quote: dict[str, Any]) -> bool:
    if _price(quote.get("last")) is None or not isinstance(quote.get("as_of"), str):
        return False
    try:
        parse_datetime(quote["as_of"])
    except (ValueError, OverflowError):
        return False
    return True


def _reported_delay(quote: dict, market: str) -> int:
    delay = quote.get("delay_seconds")
    return delay if type(delay) is int and delay >= 0 else DELAY_SECONDS[market]


def fresh_trade(quote: dict, market: str, now: datetime, a_days: set[str] | None) -> bool:
    if quote.get("stale"):
        return False
    traded = parse_datetime(quote["as_of"])
    delay = min(_reported_delay(quote, market), DELAY_SECONDS[market])
    return quote_cutoff(market, now, a_days, delay) <= traded <= now


def quote_calendar(db: Database, instruments: Iterable[dict], now: datetime) -> set[str] | None:
    if any(item["market"] == "A" for item in instruments):
        return a_trade_days(db, now.astimezone(ZoneInfo(MARKET_ZONES["A"])).year)
    return None


def current_quotes(db: Database, instruments: dict[str, dict]) -> dict[str, dict]:
    rows = db.quote_candidates(instruments)
    now = utc_now()
    a_days = quote_calendar(db, instruments.values(), now)
    selected = {}
    ranks = {}
    for q in rows:
        if not _usable_quote(q):
            continue
        key = q["instrument_id"]
        market = instruments[key]["market"]
        traded = parse_datetime(q["as_of"])
        received = parse_datetime(q["fetched_at"])
        fresh = fresh_trade(q, market, now, a_days)
        dated = not q.get("stale")
        if q["source"] == "unknown" and not dated:
            # The legacy stale flag also covered dated quotes already expired at receipt.
            delay = min(_reported_delay(q, market), DELAY_SECONDS[market])
            dated = traded < quote_cutoff(market, received, a_days, delay)
        rank = (fresh, dated, traded, received, q["source"] != "unknown")
        if key not in ranks or rank > ranks[key]:
            ranks[key] = rank
            selected[key] = {
                **q, "stale": not fresh or q["refresh_failed"], "delay_seconds": _reported_delay(q, market),
                "currency": instruments[key]["currency"], "market_status": market_status(market, now, a_days)[0],
            }
    return selected


def _quote_time(moment: datetime | None) -> dict[str, Any]:
    return {"as_of": isoformat(moment or utc_now()), "stale": moment is None}


def _epoch_time(timestamp: int | float | None) -> dict[str, Any]:
    return _quote_time(datetime.fromtimestamp(timestamp, tz=ZoneInfo("UTC")) if timestamp else None)


def parse_tencent(payload: bytes | str) -> dict[str, dict[str, Any]]:
    text = payload.decode("gbk", errors="replace") if isinstance(payload, bytes) else payload
    quotes: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        match = re.match(r"\s*v_([a-zA-Z0-9.]+)=\"(.*)\";", line)
        if not match:
            continue
        code, body = match.groups()
        fields = body.split("~")
        if len(fields) < 4 or not fields[2]:
            continue
        market = "HK" if code.lower().startswith("hk") else "US" if code.lower().startswith("us") else "A"
        suffix = "HK" if market == "HK" else "US" if market == "US" else {"sh": "SH", "sz": "SZ", "bj": "BJ"}.get(code[:2].lower(), "")
        raw_symbol = fields[2].upper()
        symbol = {".IXIC": "IXIC", ".DJI": "DJI", ".INX": "SPX"}.get(
            raw_symbol, re.sub(r"\.(?:OQ|N|AM)$", "", raw_symbol),
        )
        instrument_id = f"{symbol}.{suffix}"
        last = _number(fields, 3)
        prev_close = _number(fields, 4)
        change = _number(fields, 31)
        change_pct = _number(fields, 32)
        if change is None and last is not None and prev_close is not None:
            change = last - prev_close
        if change_pct is None and change is not None and prev_close:
            change_pct = change / prev_close * 100
        local = None
        raw_time = fields[30] if len(fields) > 30 else ""
        for fmt in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                local = datetime.strptime(raw_time, fmt).replace(tzinfo=ZoneInfo(MARKET_ZONES[market]))
                break
            except ValueError:
                continue
        volume = _number(fields, 6)
        turnover = _number(fields, 37)
        if market == "A":
            volume = volume * 100 if volume is not None else None
            turnover = turnover * 10000 if turnover is not None else None
        quotes[instrument_id] = {
            "instrument_id": instrument_id,
            "last": last,
            "open": _price(_number(fields, 5)),
            "high": _price(_number(fields, 33)),
            "low": _price(_number(fields, 34)),
            "change": change,
            "change_pct": change_pct,
            "volume": volume,
            "turnover": turnover,
            "prev_close": prev_close,
            **_quote_time(local),
            "delay_seconds": DELAY_SECONDS[market],
        }
    return quotes


def parse_sina(payload: bytes) -> dict[str, dict[str, Any]]:
    quotes = {}
    for match in SINA_LINE.finditer(payload.decode("gbk", errors="replace")):
        code, body = match.groups()
        fields = body.split(",")
        if code.startswith("rt_hk"):
            if len(fields) < 19:
                continue
            key = code[5:] + ".HK"
            opening, previous, high, low, last = fields[2:7]
            turnover, volume = fields[11:13]
            day, clock = fields[17:19]
            date_format = "%Y/%m/%d %H:%M:%S"
            delay = DELAY_SECONDS["HK"]
        else:
            if len(fields) < 33 or fields[32] != "00":
                continue
            key = code[2:] + "." + code[:2].upper()
            opening, previous, last, high, low = fields[1:6]
            volume, turnover = fields[8:10]
            day, clock = fields[30:32]
            date_format = "%Y-%m-%d %H:%M:%S"
            delay = 3
        price, prev_close = _price(last), _price(previous)
        shares = _finite_number(volume)
        # HK can repeat yesterday's close with today's timestamp and zero shares.
        if price is None or shares is None or shares <= 0:
            continue
        try:
            local = datetime.strptime(f"{day} {clock}", date_format).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        except ValueError:
            continue
        change = price - prev_close if prev_close is not None else None
        quotes[key] = {
            "instrument_id": key, "last": price, "open": _price(opening), "high": _price(high), "low": _price(low),
            "prev_close": prev_close, "change": change, "change_pct": change / prev_close * 100 if prev_close else None,
            "volume": shares, "turnover": _finite_number(turnover), **_quote_time(local), "delay_seconds": delay,
        }
    return quotes


def quote_batches(instruments: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(instruments), BATCH_SIZE):
        yield instruments[start:start + BATCH_SIZE]


def fetch_tencent_batch(client: httpx.Client, batch: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    response = client.get(TENCENT_URL + ",".join(tencent_code(item) for item in batch))
    response.raise_for_status()
    return parse_tencent(response.content)


def fetch_sina_batch(client: httpx.Client, batch: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    codes = [("rt_" if item["market"] == "HK" else "") + tencent_code(item) for item in batch]
    response = client.get(SINA_URL + ",".join(codes), headers={"Referer": "https://finance.sina.com.cn"})
    response.raise_for_status()
    return parse_sina(response.content)


class QuoteService:
    def __init__(
        self, db: Database, client: httpx.Client | None = None, *, finnhub_api_key: str = "",
        settings: Settings | None = None,
    ):
        self.db = db
        self.client = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=True)
        self.finnhub_api_key = finnhub_api_key
        self.settings = settings or get_settings()

    def close(self) -> None:
        self.client.close()

    def _batch_quotes(
        self, source: str, instruments: list[dict[str, Any]],
        fetch: Callable[[httpx.Client, list[dict[str, Any]]], dict[str, dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        result = {}
        for batch in quote_batches(instruments):
            if not self.db.begin_source_attempt(source):
                break
            try:
                quotes = fetch(self.client, batch)
                requested = {item["id"] for item in batch}
                received = isoformat(utc_now())
                usable = {key: {**q, "fetched_at": received} for key, q in quotes.items()
                          if key in requested and _usable_quote(q)}
            except Exception as exc:
                self.db.record_source_error(source, exc)
                logger.warning("Quote batch %s failed: %s", source, type(exc).__name__)
                continue
            if usable:
                self.db.record_source_success(source, partial=usable.keys() != requested)
                result.update(usable)
            else:
                self.db.record_source_error(source)
        return result

    def _tencent(self, instruments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return self._batch_quotes("tencent_quotes", instruments, fetch_tencent_batch)

    def _sina(self, instruments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return self._batch_quotes("sina_quotes", [item for item in instruments if supports_sina(item)], fetch_sina_batch)

    def _yahoo(self, instrument: dict[str, Any]) -> dict[str, Any] | None:
        response = self.client.get(
            YAHOO_CHART_URL.format(symbol=yahoo_symbol(instrument)),
            # chartPreviousClose is relative to the start of the requested window.
            params={"range": "1d", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        meta = result["meta"]
        last = meta.get("regularMarketPrice")
        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
        change = last - prev_close if last is not None and prev_close is not None else None
        timestamp = meta.get("regularMarketTime")
        timestamps = result.get("timestamp") or []
        zone = ZoneInfo(MARKET_ZONES[instrument["market"]])
        session_prices = {}
        if timestamp and timestamps and (
            datetime.fromtimestamp(timestamps[-1], tz=zone).date() == datetime.fromtimestamp(timestamp, tz=zone).date()
        ):
            daily_quote = (result.get("indicators", {}).get("quote") or [{}])[0]
            for field in ("open", "high", "low"):
                values = daily_quote.get(field) or []
                if len(values) >= len(timestamps):
                    session_prices[field] = _price(values[len(timestamps) - 1])
        return {
            "instrument_id": instrument["id"], "last": last, "change": change,
            "open": _price(meta.get("regularMarketOpen")) or session_prices.get("open"),
            "high": _price(meta.get("regularMarketDayHigh")) or session_prices.get("high"),
            "low": _price(meta.get("regularMarketDayLow")) or session_prices.get("low"),
            "change_pct": change / prev_close * 100 if change is not None and prev_close else None,
            "volume": meta.get("regularMarketVolume"), "turnover": None, "prev_close": prev_close,
            **_epoch_time(timestamp),
            "delay_seconds": 60 if instrument["market"] == "US" else 900,
        }

    def _eastmoney(self, instrument: dict[str, Any]) -> dict[str, Any] | None:
        suffix = instrument["id"].rsplit(".", 1)[1]
        market_id = {"SH": "1", "SZ": "0", "BJ": "0", "HK": "116"}.get(suffix)
        if not market_id:
            return None
        if not akshare_spacing.try_start():
            raise _SpacingBusy
        response = self.client.get(EASTMONEY_URL, params={
            "secid": f"{market_id}.{instrument['symbol']}",
            "fields": "f43,f44,f45,f46,f59,f60,f169,f170,f47,f48,f86",
        })
        response.raise_for_status()
        data = response.json().get("data") or {}
        if not data or data.get("f43") in {None, "-"}:
            return None
        precision = data.get("f59")
        if not isinstance(precision, int) or not 0 <= precision <= 8:
            precision = 3 if instrument["market"] == "HK" else 2
        scale = 10 ** precision
        last = float(data["f43"]) / scale
        prev_close = float(data["f60"]) / scale if data.get("f60") not in {None, "-"} else None
        timestamp = data.get("f86")
        volume = _finite_number(data.get("f47"))
        if volume is not None and instrument["market"] == "A":
            volume *= 100  # Eastmoney reports mainland volume in lots, Sina and Yahoo in shares.
        return {
            "instrument_id": instrument["id"], "last": last,
            "open": _price(data.get("f46"), scale),
            "high": _price(data.get("f44"), scale),
            "low": _price(data.get("f45"), scale),
            "change": float(data["f169"]) / scale if data.get("f169") not in {None, "-"} else None,
            "change_pct": float(data["f170"]) / 100 if data.get("f170") not in {None, "-"} else None,
            "volume": volume, "turnover": data.get("f48"), "prev_close": prev_close,
            **_epoch_time(timestamp),
            "delay_seconds": DELAY_SECONDS[instrument["market"]],
        }

    def _finnhub(self, instrument: dict[str, Any]) -> dict[str, Any] | None:
        response = self.client.get(
            FINNHUB_QUOTE_URL,
            params={"symbol": instrument["symbol"]},
            headers={"X-Finnhub-Token": self.finnhub_api_key},
            follow_redirects=False,
        )
        response.raise_for_status()
        data = response.json()
        last = _price(data.get("c"))
        if last is None:
            return None
        timestamp = data.get("t")
        return {
            "instrument_id": instrument["id"], "last": last,
            "open": _price(data.get("o")), "high": _price(data.get("h")), "low": _price(data.get("l")),
            "change": data.get("d"), "change_pct": data.get("dp"),
            "volume": None, "turnover": None, "prev_close": _price(data.get("pc")),
            **_epoch_time(timestamp),
            "delay_seconds": 60,
        }

    def _fallback_quotes(self, instrument: dict[str, Any], cooling: set[str]) -> Iterator[dict]:
        providers = [("yahoo_quotes", self._yahoo)]
        if instrument["market"] != "US" and not instrument.get("is_index"):
            providers.insert(0, ("eastmoney_quotes", self._eastmoney))
        if self.finnhub_api_key and instrument["market"] == "US" and not instrument.get("is_index"):
            providers.append(("finnhub_quotes", self._finnhub))
        for source, fetch in providers:
            if source in cooling or not self.settings.quote_provider_enabled(source):
                continue
            if not self.db.begin_source_attempt(source):
                cooling.add(source)
                continue
            try:
                quote = fetch(instrument)
            except _SpacingBusy:
                self.db.release_source_probe(source)
                continue
            except Exception as exc:
                self.db.record_source_error(source, exc)
                logger.warning("Quote fallback %s failed for %s: %s", source, instrument["id"], type(exc).__name__)
            else:
                if quote and _usable_quote(quote):
                    receipt = {**quote, "source": source.removesuffix("_quotes"), "fetched_at": isoformat(utc_now())}
                    self.db.record_source_success(source)
                    yield receipt
                else:
                    self.db.record_source_error(source)

    def refresh_quotes(self, instruments: list[dict]) -> dict[str, list[dict]]:
        """Persist feed observations, returning only fresh receipts from this invocation."""
        a_days = quote_calendar(self.db, instruments, utc_now())
        catalog = {item["id"]: item for item in instruments}
        observations = []
        fresh_ids = set()

        def receive(key: str, source: str, quote: dict) -> bool:
            if key not in catalog or not _usable_quote(quote):
                return False
            received = parse_datetime(quote["fetched_at"]) if "fetched_at" in quote else utc_now()
            traded = parse_datetime(quote["as_of"])
            market = catalog[key]["market"]
            q = {**quote, "source": source, "as_of": isoformat(traded), "fetched_at": isoformat(received),
                 "delay_seconds": _reported_delay(quote, market),
                 "stale": bool(quote.get("stale") or traded > received)}
            for field in ("last", "open", "high", "low", "prev_close", "change", "change_pct", "volume", "turnover"):
                q[field] = _finite_number(q.get(field))
            observations.append(q)
            if fresh_trade(q, market, received, a_days):
                fresh_ids.add(key)
                return fresh_trade(q, market, utc_now(), a_days)
            return False

        pending = set(catalog)
        for source, batch_fetch in (("tencent", self._tencent), ("sina", self._sina)):
            if not self.settings.quote_provider_enabled(source):
                continue
            batch = [item for key, item in catalog.items() if key in pending]
            if not batch:
                break
            for key, quote in batch_fetch(batch).items():
                if key in pending and receive(key, source, quote):
                    pending.remove(key)
        cooling: set[str] = set()
        for key, item in catalog.items():
            if key in pending:
                for quote in self._fallback_quotes(item, cooling):
                    if receive(key, quote["source"], quote):
                        break
        advances = self.db.cache_quotes(observations, failed_ids=catalog.keys() - fresh_ids,
                                        record_observations=True, a_days=a_days)
        fresh_receipts: dict[str, list[dict]] = {}
        for q in advances:
            key = q["instrument_id"]
            market = catalog[key]["market"]
            if (regular_trade(market, parse_datetime(q["as_of"]), a_days)
                    and fresh_trade(q, market, parse_datetime(q["fetched_at"]), a_days)):
                fresh_receipts.setdefault(key, []).append(q)
        return fresh_receipts

    def get_quotes(self, instruments: list[dict]) -> list[dict]:
        selected = current_quotes(self.db, {item["id"]: item for item in instruments})
        return [selected[item["id"]] for item in instruments if item["id"] in selected]
