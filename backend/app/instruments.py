from __future__ import annotations

import csv
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, TypeVar

import httpx

from .db import Database
from .eastmoney import akshare_spacing
from .timeutil import isoformat, utc_now

logger = logging.getLogger(__name__)
SEED_PATH = Path(__file__).resolve().parent / "seed" / "instruments_seed.json"
DEFAULT_WATCHLIST = ["600519.SH", "300750.SZ", "00700.HK", "09988.HK", "NVDA.US", "AAPL.US", "TSLA.US"]
SSE_SOUTHBOUND_PAGE = "https://www.sse.com.cn/services/hkexsc/disclo/eligible/"
SZSE_SOUTHBOUND_PAGE = "https://www.szse.cn/szhk/hkbussiness/underlylist/"
NASDAQ_DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir"

# Supplement market-cap coverage with names investors are likely to search by ticker.
US_TECH = frozenset("""
    AAPL AMD AMAT AMZN ANET ARM ASML AVGO COIN CRWD DELL GOOGL GOOG INTC LCID LRCX META
    MSFT MU NBIS NFLX NVDA ORCL PANW PLTR POWI QCOM RDDT RKLB SMCI SNOW TSLA TSM UBER
""".split())
US_CHINA = frozenset("""
    ATHM BABA BEKE BIDU BILI BZ CAN DQ EDU FUTU GDS HTHT HUYA IQ JD JKS LEGN LI
    MNSO MOMO NIO NTES PDD QFIN TAL TCOM TIGR TME VIPS WB WRD XPEV YMM YUMC ZTO
""".split())
US_ETFS = {
    "ARKK": "方舟创新ETF", "DIA": "道琼斯工业平均指数ETF", "EEM": "新兴市场ETF",
    "FXI": "中国大盘股ETF", "GLD": "黄金ETF", "IVV": "标普500ETF-iShares",
    "IWM": "罗素2000ETF", "JEPI": "摩根大通股票溢价收益ETF", "KWEB": "中概互联网ETF",
    "MCHI": "MSCI中国ETF", "PGJ": "纳斯达克金龙中国ETF", "QQQ": "纳斯达克100ETF-Invesco",
    "QQQM": "纳斯达克100ETF-Invesco Mini", "SCHD": "施瓦布美国红利ETF",
    "SMH": "半导体ETF-VanEck", "SOXX": "半导体ETF-iShares", "SPY": "标普500ETF-SPDR",
    "TLT": "20年以上美国国债ETF", "VGT": "美国信息技术ETF", "VOO": "标普500ETF-Vanguard",
    "VT": "全球股票ETF", "VTI": "美国全市场ETF", "VUG": "美国成长股ETF",
    "XLE": "美国能源ETF", "XLF": "美国金融ETF", "XLK": "美国科技ETF",
}
US_CHINESE_NAMES = {
    "AMD": "超威半导体", "AMAT": "应用材料", "ASML": "阿斯麦", "AVGO": "博通",
    "ARM": "安谋控股", "BEKE": "贝壳", "BILI": "哔哩哔哩", "BZ": "BOSS直聘",
    "EDU": "新东方", "FUTU": "富途控股", "GDS": "万国数据", "HTHT": "华住集团",
    "INTC": "英特尔", "IQ": "爱奇艺", "LCID": "Lucid汽车", "LI": "理想汽车",
    "MNSO": "名创优品", "MU": "美光科技", "NFLX": "奈飞", "NTES": "网易", "ORCL": "甲骨文",
    "POWI": "帕沃英蒂格盛", "QCOM": "高通", "SMCI": "超微电脑", "TAL": "好未来",
    "TCOM": "携程集团", "TIGR": "老虎证券", "TME": "腾讯音乐", "TSM": "台积电",
    "VIPS": "唯品会", "WB": "微博", "WRD": "文远知行", "XPEV": "小鹏汽车",
    "YMM": "满帮集团", "YUMC": "百胜中国", "ZTO": "中通快递",
}

COMMON_ALIASES: dict[str, list[str]] = {
    "600519.SH": ["茅台", "贵州茅台", "Maotai", "Moutai"],
    "300750.SZ": ["宁德", "宁德时代", "CATL", "曾毓群"],
    "00700.HK": ["腾讯", "腾讯控股", "Tencent", "马化腾"],
    "09988.HK": ["阿里", "阿里巴巴", "Alibaba", "BABA"],
    "03690.HK": ["美团", "Meituan", "王兴"],
    "01810.HK": ["小米", "小米集团", "Xiaomi", "雷军"],
    "NVDA.US": ["英伟达", "Nvidia", "NVIDIA", "黄仁勋", "Jensen Huang"],
    "AAPL.US": ["苹果", "Apple", "Tim Cook", "库克"],
    "TSLA.US": ["特斯拉", "Tesla", "Elon Musk", "马斯克"],
    "BABA.US": ["阿里", "阿里巴巴", "Alibaba"],
    "PDD.US": ["拼多多", "PDD", "Pinduoduo", "Temu"],
    "JD.US": ["京东", "JD", "JD.com"],
    "BIDU.US": ["百度", "Baidu"],
    "NIO.US": ["蔚来", "NIO"],
    "MSFT.US": ["微软", "Microsoft"],
    "GOOGL.US": ["谷歌", "Google", "Alphabet"],
    "AMZN.US": ["亚马逊", "Amazon"],
    "META.US": ["Meta", "Facebook", "脸书"],
}

COMMON_NAMES_EN = {
    "600519.SH": "Kweichow Moutai",
    "300750.SZ": "Contemporary Amperex Technology",
    "00700.HK": "Tencent Holdings",
    "09988.HK": "Alibaba Group",
    "03690.HK": "Meituan",
    "01810.HK": "Xiaomi",
}


def with_aliases(item: dict[str, Any]) -> dict[str, Any]:
    aliases = list(dict.fromkeys([*item.get("aliases", []), *COMMON_ALIASES.get(item["id"], [])]))
    item["aliases"] = aliases
    if item["id"] in COMMON_NAMES_EN and not item.get("name_en"):
        item["name_en"] = COMMON_NAMES_EN[item["id"]]
    return item


def load_seed(db: Database, seed_path: Path = SEED_PATH) -> int:
    raw = seed_path.read_bytes()
    version = hashlib.sha256(raw).hexdigest()
    if db.get_meta("instruments_seed_version") == version:
        return 0
    payload = json.loads(raw)
    items = [with_aliases(item) for item in payload["items"]]
    return db.upsert_instruments(
        items, seed_version=version, stock_connect_as_of=payload.get("stock_connect_as_of"),
    )


def seed_watchlist(db: Database) -> None:
    if db.get_meta("watchlist_seeded"):
        return
    for instrument_id in DEFAULT_WATCHLIST:
        if db.get_instrument(instrument_id):
            db.add_watchlist(instrument_id)
    db.set_meta("watchlist_seeded", "1")


def _a_instrument(code: str, name: str, exchange: str) -> dict[str, Any]:
    suffix = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ"}[exchange]
    return with_aliases({
        "id": f"{code}.{suffix}", "market": "A", "exchange": exchange, "symbol": code,
        "name_zh": name, "name_en": None, "currency": "CNY", "tradable_for_mainland": True,
        "hk_stock_connect": None, "instrument_type": "equity", "aliases": [],
    })


def _frame_records(frame: Any) -> list[dict[str, Any]]:
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def _hk_item(code: str, name_zh: str, name_en: str, instrument_type: str | None) -> dict[str, Any]:
    code = code.strip().zfill(5)
    if not code.isascii() or not code.isdigit() or len(code) != 5 or code == "00000":
        raise ValueError("Invalid Stock Connect security")
    return with_aliases({
        "id": f"{code}.HK", "market": "HK", "exchange": "HKEX", "symbol": code,
        "name_zh": name_zh.strip() or None, "name_en": name_en.strip() or None, "currency": "HKD",
        "instrument_type": instrument_type,
        "tradable_for_mainland": True, "hk_stock_connect": True, "aliases": [],
    })


def _fetch_hk_from_sse() -> tuple[str, list[dict[str, Any]]]:
    response = httpx.get("https://query.sse.com.cn/commonQuery.do", params={
        "sqlId": "COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L", "isPagination": "true",
        "pageHelp.pageSize": 2000, "pageHelp.pageNo": 1, "pageHelp.beginPage": 1,
        "pageHelp.cacheSize": 1, "pageHelp.endPage": 1, "keyword": "",
    }, headers={"User-Agent": "Mozilla/5.0", "Referer": SSE_SOUTHBOUND_PAGE}, timeout=20)
    response.raise_for_status()
    payload = response.json()
    rows = payload["result"]
    items = [
        _hk_item(row["SECURITY_CODE"], row.get("ABBR_CN") or "", row.get("ABBR_EN") or "",
                 {"ETF": "etf", "股票": "equity"}.get(row["SECURITY_TYPE"]))
        for row in rows
    ]
    dates = {date.fromisoformat(row["UPDATE_DATE"]).isoformat() for row in rows}
    if len(dates) != 1:
        raise ValueError("SSE Stock Connect list has inconsistent dates")
    return dates.pop(), _complete_hk_list(items, int(payload["pageHelp"]["total"]))


def _fetch_hk_from_szse() -> tuple[str, list[dict[str, Any]]]:
    import pandas as pd

    params = {"CATALOGID": "SGT_GGTBDQD", "TABKEY": "tab1"}
    headers = {"User-Agent": "Mozilla/5.0", "Referer": SZSE_SOUTHBOUND_PAGE}
    endpoint = "https://www.szse.cn/api/report/ShowReport"
    with httpx.Client(headers=headers, timeout=20) as client:
        metadata = client.get(endpoint + "/data", params={**params, "SHOWTYPE": "JSON", "PAGENO": 1})
        metadata.raise_for_status()
        details = metadata.json()[0]["metadata"]
        response = client.get(endpoint, params={**params, "SHOWTYPE": "xlsx"})
        response.raise_for_status()
    rows = _frame_records(pd.read_excel(BytesIO(response.content), dtype=str))
    items = [
        _hk_item(row["证券代码"], row.get("中文简称") or "", row.get("英文简称") or "",
                 "etf" if "ETF" in (row.get("中文简称") or "").upper() else None)
        for row in rows
    ]
    return date.fromisoformat(details["subname"]).isoformat(), _complete_hk_list(items, int(details["recordcount"]))


def _complete_hk_list(items: list[dict[str, Any]], total: int) -> list[dict[str, Any]]:
    if len(items) != total or len({item["id"] for item in items}) != total or total == 0:
        raise ValueError("Incomplete Stock Connect list")
    return items


def _us_item(symbol: str, listing: tuple[str, str, bool], name: str | None = None) -> dict[str, Any]:
    exchange, official_name, is_etf = listing
    item = with_aliases({
        "id": f"{symbol}.US", "market": "US", "exchange": exchange, "symbol": symbol,
        "name_zh": US_ETFS.get(symbol) or US_CHINESE_NAMES.get(symbol), "name_en": name or official_name,
        "currency": "USD", "instrument_type": "etf" if is_etf else "equity" if symbol in US_TECH | US_CHINA else None,
        "tradable_for_mainland": True, "hk_stock_connect": None, "aliases": [],
    })
    if not item["name_zh"]:
        chinese = next((alias for alias in item["aliases"] if any("\u4e00" <= char <= "\u9fff" for char in alias)), None)
        item["name_zh"] = chinese
    return item


def _fetch_nasdaq_screener() -> list[dict[str, Any]]:
    headers = {
        "User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/",
    }
    response = httpx.get("https://api.nasdaq.com/api/screener/stocks", params={
        "tableonly": "true", "limit": 25, "offset": 0, "download": "true",
    }, headers=headers, timeout=20)
    response.raise_for_status()
    rows = response.json()["data"]["rows"]
    if len(rows) < 1800:
        raise ValueError("Incomplete Nasdaq stock screener")
    return rows


def _fetch_us_listings() -> dict[str, tuple[str, str, bool]]:
    listings = {}
    exchanges = {"N": "NYSE", "P": "NYSE Arca", "A": "NYSE American", "Z": "Cboe BZX",
                 "V": "IEX", "L": "LTSE", "U": "MEMX", "M": "NYSE Texas"}
    with httpx.Client(headers={"User-Agent": "Mozilla/5.0"}, timeout=20) as client:
        for filename, symbol_key in (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol")):
            response = client.get(f"{NASDAQ_DIRECTORY}/{filename}")
            response.raise_for_status()
            rows = csv.DictReader(response.text.splitlines(), delimiter="|")
            count = 0
            for row in rows:
                if row.get("Test Issue") != "N":
                    continue
                exchange = "NASDAQ" if symbol_key == "Symbol" else exchanges.get(row["Exchange"])
                if exchange and row[symbol_key] and row["Security Name"]:
                    listings[row[symbol_key]] = (exchange, row["Security Name"], row["ETF"] == "Y")
                    count += 1
            if count < 1000:
                raise ValueError("Incomplete Nasdaq Trader symbol directory")
    return listings


def _us_items(rows: list[dict[str, Any]], listings: dict[str, tuple[str, str, bool]]) -> list[dict[str, Any]]:

    def market_cap(row: dict[str, Any]) -> float:
        try:
            return float(row.get("marketCap") or 0)
        except (TypeError, ValueError):
            return 0

    items = {}
    for row in sorted(rows, key=market_cap, reverse=True):
        symbol = str(row.get("symbol") or "").upper()
        listing = listings.get(symbol)
        if not listing or listing[2]:
            continue
        items[symbol] = _us_item(symbol, listing, row.get("name"))
        if len(items) >= 1800:
            break
    for symbol in sorted(US_TECH | US_CHINA | US_ETFS.keys()):
        listing = listings.get(symbol)
        if symbol not in items and listing:
            items[symbol] = _us_item(symbol, listing)
    return list(items.values())


@dataclass(frozen=True)
class InstrumentCatalog:
    items: list[dict[str, Any]]
    stock_connect_as_of: str
    source_counts: dict[str, int]


T = TypeVar("T")


def _read_source(db: Database | None, name: str, fetch: Callable[[], T]) -> T:
    if db is not None and not db.begin_source_attempt(name):
        raise ValueError(f"Instrument source is cooling: {name}")
    try:
        result = fetch()
    except Exception as exc:
        if db is not None:
            db.record_source_error(name, exc)
        raise
    if db is not None:
        db.record_source_success(name)
    return result


def _fetch_a_board(fetch: Callable[..., Any], exchange: str, **kwargs: str) -> list[dict[str, Any]]:
    # AkShare caches exchange directories for the process lifetime.
    clear = getattr(fetch, "cache_clear", None)
    if clear:
        clear()
    items = []
    akshare_spacing.wait()
    for row in _frame_records(fetch(**kwargs)):
        code = str(row.get("证券代码") or row.get("A股代码") or "").strip().zfill(6)
        name = str(row.get("证券简称") or row.get("A股简称") or "").strip()
        if len(code) != 6 or not code.isascii() or not code.isdigit() or code == "000000" or not name:
            raise ValueError("Invalid A-share security")
        items.append(_a_instrument(code, name, exchange))
    if not items or len({item["id"] for item in items}) != len(items):
        raise ValueError("Incomplete A-share board")
    return items


def fetch_live_instruments(db: Database | None = None) -> InstrumentCatalog:
    import akshare as ak

    sh_date, sh_hk = _read_source(db, "instruments_sse_southbound", _fetch_hk_from_sse)
    sz_date, sz_hk = _read_source(db, "instruments_szse_southbound", _fetch_hk_from_szse)
    hk_items = {item["id"]: item for item in sz_hk}
    for item in sh_hk:
        current = hk_items.get(item["id"], {})
        hk_items[item["id"]] = {**current, **{key: value for key, value in item.items() if value is not None}}

    a_items = []
    counts = {"sse_southbound": len(sh_hk), "szse_southbound": len(sz_hk)}
    boards = (
        ("sse_main", ak.stock_info_sh_name_code, "SSE", {"symbol": "主板A股"}),
        ("sse_star", ak.stock_info_sh_name_code, "SSE", {"symbol": "科创板"}),
        ("szse_a", ak.stock_info_sz_name_code, "SZSE", {"symbol": "A股列表"}),
        ("bse", ak.stock_info_bj_name_code, "BSE", {}),
    )
    for key, fetch, exchange, params in boards:
        board = _read_source(db, f"instruments_{key}", lambda: _fetch_a_board(fetch, exchange, **params))
        counts[key] = len(board)
        a_items.extend(board)

    listings = _read_source(db, "instruments_nasdaq_symbols", _fetch_us_listings)
    try:
        us_rows = _read_source(db, "instruments_nasdaq_screener", _fetch_nasdaq_screener)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        if db is None:
            raise
        logger.warning("Nasdaq screener unavailable for instrument refresh: %s", type(exc).__name__)
        us_rows = []  # Retain the existing broad catalog and refresh the tracked symbols.
    us_items = _us_items(us_rows, listings)
    counts["nasdaq_symbols"] = len(listings)
    counts["nasdaq_screener"] = len(us_rows)
    return InstrumentCatalog([*a_items, *hk_items.values(), *us_items], min(sh_date, sz_date), counts)


def refresh_instruments(db: Database) -> int:
    catalog = fetch_live_instruments(db)
    count = db.upsert_instruments(catalog.items, stock_connect_as_of=catalog.stock_connect_as_of)
    today = datetime.now(timezone.utc).date().isoformat()
    db.set_meta("instruments_refreshed_on", today)
    db.set_meta("instruments_refreshed_at", isoformat(utc_now()) or "")
    return count


def refresh_instruments_daily(db: Database) -> int | None:
    today = datetime.now(timezone.utc).date().isoformat()
    if db.get_meta("instruments_refreshed_on") == today or db.get_meta("instruments_refresh_attempted_on") == today:
        return None
    db.set_meta("instruments_refresh_attempted_on", today)
    return refresh_instruments(db)
