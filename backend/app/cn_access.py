from __future__ import annotations

from .db import Database
from .instruments import US_CHINA
from .schemas import CnAccess, CnProxy


def _etf(instrument_id: str, name: str, why: str) -> CnProxy:
    return CnProxy(instrument_id=instrument_id, symbol=instrument_id.split(".")[0], name_zh=name, why=why)


# AKShare exchange-prefixed ETF directory and fund disclosures, verified in docs/BACKEND.md.
NASDAQ_100 = _etf("513100.SH", "纳指ETF国泰", "跟踪纳指100")
SP_500 = _etf("513500.SH", "标普500ETF博时", "跟踪标普500")
NASDAQ_TECH = _etf("159509.SZ", "纳指科技ETF景顺", "纳斯达克科技股")
CHINA_INTERNET = _etf("513050.SH", "中概互联网ETF易方达", "海外中国互联网")
HANG_SENG = _etf("159920.SZ", "恒生ETF华夏", "跟踪恒生指数")
HANG_SENG_TECH = _etf("513180.SH", "恒生科技ETF华夏", "恒生科技主题")
PROXY_ETFS = (NASDAQ_100, SP_500, NASDAQ_TECH, CHINA_INTERNET, HANG_SENG, HANG_SENG_TECH)
CHIP_STOCKS = frozenset("AMD AMAT ARM ASML AVGO INTC LRCX MU NVDA POWI QCOM TSM".split())


def seed_proxy_etfs(db: Database) -> None:
    existing = db.get_instruments(etf.instrument_id for etf in PROXY_ETFS)
    updates = []
    for etf in PROXY_ETFS:
        item = {"id": etf.instrument_id, "symbol": etf.symbol, "name_zh": etf.name_zh,
                "exchange": "SSE" if etf.instrument_id.endswith(".SH") else "SZSE",
                "market": "A", "currency": "CNY", "instrument_type": "etf", "tradable_for_mainland": True}
        stored = existing.get(etf.instrument_id, {})
        if any(stored.get(key) != value for key, value in item.items()):
            updates.append({**item, "aliases": stored.get("aliases", [])})
    if updates:
        db.upsert_instruments(updates)


def mainland_access(instrument: dict | None) -> CnAccess | None:
    if not instrument:
        return None
    market, symbol = instrument["market"], instrument["symbol"]
    if instrument.get("instrument_type") == "index":
        return CnAccess(route="NONE", note="指数无法直接买卖")
    if market == "A":
        if instrument.get("instrument_type") == "etf":
            note = "境内场内ETF可直接买"
        elif instrument["exchange"] == "BSE" or instrument["id"].endswith(".BJ"):
            note = "北交所，需50万资产+2年经验"
        elif symbol.startswith(("300", "301")):
            note = "创业板，需10万资产+2年经验"
        elif symbol.startswith(("688", "689")):
            note = "科创板，需50万资产+2年经验"
        else:
            note = "A股可直接买"
        return CnAccess(route="A", note=note)
    if market == "HK":
        if instrument.get("hk_stock_connect"):
            return CnAccess(route="HK_CONNECT", note="港股通可买，需证券资产50万")
        return CnAccess(route="NONE", note="不在港股通，境内难直接买", proxies=[HANG_SENG, HANG_SENG_TECH])
    if market == "US":
        proxies = [NASDAQ_100, SP_500]
        if symbol in CHIP_STOCKS:
            proxies = [NASDAQ_TECH, NASDAQ_100]
        elif symbol in US_CHINA:
            proxies = [CHINA_INTERNET]
        return CnAccess(route="QDII", note="美股无法直接买，可看QDII ETF", proxies=proxies)
    return None
