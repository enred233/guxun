from dataclasses import replace

import pytest
from stocknews_scoring import InstrumentRef

from app.cn_access import PROXY_ETFS, mainland_access, seed_proxy_etfs
from app.news_store import NewsStore
from app.quotes import QuoteService
from app.timeutil import parse_datetime
from test_news import raw, score


@pytest.mark.parametrize(("symbol", "exchange", "note"), [
    ("600519", "SH", "A股可直接买"), ("000001", "SZ", "A股可直接买"),
    ("300750", "SZ", "创业板，需10万资产+2年经验"), ("301001", "SZ", "创业板，需10万资产+2年经验"),
    ("688981", "SH", "科创板，需50万资产+2年经验"), ("689009", "SH", "科创板，需50万资产+2年经验"),
    ("920001", "BJ", "北交所，需50万资产+2年经验"),
])
def test_mainland_board_access(symbol, exchange, note):
    access = mainland_access({"market": "A", "symbol": symbol, "exchange": exchange, "id": f"{symbol}.{exchange}"})
    assert (access.route, access.note, access.proxies) == ("A", note, [])


@pytest.mark.parametrize(("key", "expected"), [
    ("AAPL.US", ["513100.SH", "513500.SH"]), ("NVDA.US", ["159509.SZ", "513100.SH"]),
    ("ARM.US", ["159509.SZ", "513100.SH"]), ("BABA.US", ["513050.SH"]), ("NIO.US", ["513050.SH"]),
    ("00700.HK", []),
])
def test_access_uses_highest_relevance_in_list_and_detail(client, db, key, expected):
    item = raw("Company announces changes to the board")
    store = NewsStore(db)
    store.add_many([item])
    store.save_score(replace(score(item.id, 63), instruments=[InstrumentRef("600519.SH", .4), InstrumentRef(key, .8)]))
    access = client.get("/v1/news").json()["items"][0]["cn_access"]
    assert access == client.get(f"/v1/news/{item.id}").json()["cn_access"]
    assert access == client.get(f"/v1/instruments/{key}").json()["cn_access"]
    assert access["route"] == ("HK_CONNECT" if key.endswith(".HK") else "QDII")
    assert [proxy["instrument_id"] for proxy in access["proxies"]] == expected


def test_removed_hk_member_and_seeded_etfs_have_reachable_quotes(client, db, monkeypatch):
    monkeypatch.setattr("app.quotes.utc_now", lambda: parse_datetime("2026-11-24T01:30:05Z"))
    db.upsert_instruments([{**db.get_instrument("00700.HK"), "hk_stock_connect": False, "tradable_for_mainland": False}])
    access = client.get("/v1/instruments/00700.HK").json()["cn_access"]
    assert access["route"] == "NONE"
    assert [p["instrument_id"] for p in access["proxies"]] == ["159920.SZ", "513180.SH"]

    keys = [etf.instrument_id for etf in PROXY_ETFS]
    before = db.get_instruments(keys)
    seed_proxy_etfs(db)
    assert db.get_instruments(keys) == before
    monkeypatch.setattr(QuoteService, "_tencent", lambda self, items: {
        i["id"]: {"instrument_id": i["id"], "last": 1, "as_of": "2026-11-24T01:30:00Z", "delay_seconds": 5}
        for i in items})
    client.app.state.quotes.refresh_quotes(list(before.values()))
    for proxy in PROXY_ETFS:
        instrument = client.get(f"/v1/instruments/{proxy.instrument_id}").json()
        assert (instrument["symbol"], instrument["name_zh"], instrument["market"], instrument["instrument_type"]) == (
            proxy.symbol, proxy.name_zh, "A", "etf")
    quotes = client.get("/v1/quotes", params={"instrument_ids": ",".join(keys)}).json()["items"]
    assert [q["instrument_id"] for q in quotes] == keys


@pytest.mark.parametrize("refs", [[], [InstrumentRef("UNKNOWN.US", 1), InstrumentRef("AAPL.US", .4)]])
def test_news_without_known_primary_has_null_access(client, db, refs):
    item = raw("Company announces changes to the board")
    store = NewsStore(db)
    store.add_many([item])
    store.save_score(replace(score(item.id, 63), instruments=refs))
    assert client.get(f"/v1/news/{item.id}").json()["cn_access"] is None
