from __future__ import annotations

from typing import Any


def _index(
    instrument_id: str, name_zh: str, market: str, exchange: str, currency: str,
    tencent: str, yahoo: str,
) -> dict[str, Any]:
    symbol = instrument_id.split(".", 1)[0]
    return {
        "id": instrument_id, "symbol": symbol, "name_zh": name_zh, "name_en": None,
        "market": market, "exchange": exchange, "currency": currency, "instrument_type": "index",
        "tradable_for_mainland": False, "hk_stock_connect": None, "aliases": [name_zh],
        "updated_at": "", "is_index": True, "tencent_code": tencent, "yahoo_code": yahoo,
    }


INDEX_INSTRUMENTS = [
    _index("000001.SH", "上证指数", "A", "SSE", "CNY", "sh000001", "000001.SS"),
    _index("399001.SZ", "深证成指", "A", "SZSE", "CNY", "sz399001", "399001.SZ"),
    _index("399006.SZ", "创业板指", "A", "SZSE", "CNY", "sz399006", "399006.SZ"),
    _index("HSI.HK", "恒生指数", "HK", "HKEX", "HKD", "hkHSI", "^HSI"),
    _index("HSTECH.HK", "恒生科技指数", "HK", "HKEX", "HKD", "hkHSTECH", "HSTECH.HK"),
    _index("IXIC.US", "纳斯达克综合指数", "US", "NASDAQ", "USD", "usIXIC", "^IXIC"),
    _index("DJI.US", "道琼斯工业平均指数", "US", "NYSE", "USD", "usDJI", "^DJI"),
    _index("SPX.US", "标普500指数", "US", "NYSE", "USD", "usINX", "^GSPC"),
]
INDEX_BY_ID = {item["id"]: item for item in INDEX_INSTRUMENTS}


def get_index_instrument(instrument_id: str) -> dict[str, Any] | None:
    return INDEX_BY_ID.get(instrument_id.upper())
