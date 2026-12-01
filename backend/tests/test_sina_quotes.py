from __future__ import annotations

import httpx
import pytest

from app.quotes import QuoteService, parse_sina
from app.timeutil import parse_datetime, utc_now
from test_quotes import A_SAMPLE


SH = ('var hq_str_sh600519="贵州茅台,1458.000,1460.000,1474.840,1480.000,1447.000,'
      '1474.370,1474.840,4667446,6842335769.000,100,1474.370,100,1473.500,400,1473.000,'
      '200,1472.500,100,1472.410,554,1474.840,100,1474.890,24,1474.940,200,1474.950,'
      '233,1474.990,2026-11-25,15:34:59,00,D|1100|1622324.00";')
BJ = ('var hq_str_bj920002="万达轴承,45.140,45.830,42.650,45.990,42.650,42.650,42.660,'
      '1238391,54831879.750,517,42.650,12,42.510,200,42.600,300,42.630,100,42.620,'
      '400,42.660,1197,42.670,12,42.680,50,42.700,600,42.780,2026-11-25,15:30:02,00,'
      '46.5799,0.0000,0,8300000,B,T";')
HK = ('var hq_str_rt_hk00700="TENCENT,腾讯控股,339.800,341.600,348.000,336.000,337.400,'
      '-4.200,-1.230,337.200,337.400,8047984843.690,23590022,12.265,0.000,631.641,333.000,'
      '2026/11/25,16:08:10,100|0,N|Y|Y,337.000|320.200|353.800,0|||0.000|0.000|0.000, |0,Y";')
HK_HALTED = ('var hq_str_rt_hk01160="GOLDSTONE CAP,金石资本集团,0.000,0.280,0.000,0.000,'
             '0.280,0.000,0.000,0.000,0.000,0.000,0,0.000,0.000,0.650,0.000,2026/11/25,'
             '16:08:08,100|0,N|N|Y,0.280|0.270|0.290,0|||0.000|0.000|0.000, |0,N";')


def test_sina_gbk_stock_snapshots():
    quotes = parse_sina("\n".join([SH, BJ, HK, HK_HALTED, 'var hq_str_sz000001="";']).encode("gbk"))
    assert set(quotes) == {"600519.SH", "920002.BJ", "00700.HK"}
    fields = ["last", "open", "high", "low", "prev_close", "volume", "turnover", "as_of", "delay_seconds", "stale"]
    assert [quotes["600519.SH"][k] for k in fields] == [
        1474.84, 1458, 1480, 1447, 1460, 4667446, 6842335769, "2026-11-25T07:34:59Z", 3, False,
    ]
    assert [quotes["920002.BJ"][k] for k in fields] == [
        42.65, 45.14, 45.99, 42.65, 45.83, 1238391, 54831879.75, "2026-11-25T07:30:02Z", 3, False,
    ]
    assert [quotes["00700.HK"][k] for k in fields] == [
        337.4, 339.8, 348, 336, 341.6, 23590022, 8047984843.69, "2026-11-25T08:08:10Z", 900, False,
    ]
    assert quotes["600519.SH"]["change"] == pytest.approx(14.84)
    assert quotes["00700.HK"]["change_pct"] == pytest.approx(-4.2 / 341.6 * 100)


@pytest.mark.parametrize("row", [
    SH.replace(",00,D|", ",03,D|"), BJ.replace(",00,46.", ",04,46."),
    SH.replace(",1474.840,1480", ",0,1480"), HK.replace(",337.400,-4.", ",NaN,-4."),
    SH.replace("15:34:59", "--"), HK.replace("2026/11/25", "2026/11/40"),
])
def test_sina_omits_halts_invalid_prices_and_undated_rows(row):
    assert parse_sina(row.encode("gbk")) == {}


@pytest.mark.parametrize("tencent_available", [False, True])
def test_sina_repairs_only_missing_quotes(db, monkeypatch, tencent_available):
    now = parse_datetime("2026-11-25T02:00:03Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    ids = ["00700.HK", "600519.SH"]
    instruments = db.get_instruments(ids)
    db.cache_quote({"instrument_id": ids[0], "last": 4, "delay_seconds": 900, "as_of": "2020-01-01T00:00:00Z"})
    with db.connect() as conn:
        conn.execute("UPDATE quotes_cache SET fetched_at='2020-01-01T00:00:00Z'")
    urls = []

    def get(request):
        urls.append((request.url.host, request.url.path))
        if request.url.host == "qt.gtimg.cn":
            if not tencent_available:
                raise httpx.ConnectError("unavailable")
            row = A_SAMPLE.replace("20261124093000", "20261125100000")
            return httpx.Response(200, content=row.encode("gbk"))
        assert request.headers["Referer"] == "https://finance.sina.com.cn"
        # Include the SH quote even when unrequested to test response scoping.
        rows = HK.replace("16:08:10", "10:00:00") + "\n" + SH.replace("15:34:59", "10:00:00")
        return httpx.Response(200, content=rows.encode("gbk"))

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        items = [instruments[key] for key in ids]
        service.refresh_quotes(items)
        result = service.get_quotes(items)
        assert service.get_quotes(items) == result
    assert urls == [
        ("qt.gtimg.cn", "/q=hk00700,sh600519"),
        ("hq.sinajs.cn", "/list=rt_hk00700" if tencent_available else "/list=rt_hk00700,sh600519"),
    ]
    assert [(q["instrument_id"], q["last"], q["stale"]) for q in result] == [
        ("00700.HK", 337.4, False), ("600519.SH", 1500.10 if tencent_available else 1474.84, False),
    ]
    health = db.source_health()
    assert health["sina_quotes"]["status"] == "ok"
    assert health["sina_quotes"]["error_count"] == 0
    assert health["tencent_quotes"]["error_count"] == 1


def test_failed_middle_batch_preserves_other_batches_and_order(db, monkeypatch):
    monkeypatch.setattr("app.quotes.utc_now", lambda: parse_datetime("2026-11-25T07:35:00Z"))
    items = [
        {"id": f"{symbol}.SH", "symbol": str(symbol), "market": "A", "currency": "CNY"}
        for symbol in range(600000, 600163)
    ]
    sizes = {"qt.gtimg.cn": [], "hq.sinajs.cn": []}

    def get(request):
        host = request.url.host
        codes = request.url.path.split("=")[1].split(",")
        sizes[host].append(len(codes))
        if host == "qt.gtimg.cn":
            if len(sizes[host]) == 2:
                return httpx.Response(503)
            # Return the first symbol in each successful chunk.
            row = A_SAMPLE.replace("600519", codes[0][2:]).replace("20261124093000", "20261125150000")
            return httpx.Response(200, content=row.encode("gbk"))
        rows = [SH.replace("sh600519", code) for code in codes]
        return httpx.Response(200, content="\n".join(rows).encode("gbk"))

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes(items)
        result = service.get_quotes(items)
    assert sizes == {"qt.gtimg.cn": [80, 80, 3], "hq.sinajs.cn": [80, 80, 1]}
    assert [q["instrument_id"] for q in result] == [i["id"] for i in items]
    assert [q["instrument_id"] for q in result if q["last"] == 1500.10] == ["600000.SH", "600160.SH"]
    assert db.source_health()["tencent_quotes"]["error_count"] == 3


def test_sina_supplies_missing_trade_time_and_uses_its_own_delay(db, monkeypatch):
    now = parse_datetime("2026-11-25T02:15:03Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    item = db.get_instrument("600519.SH")

    def get(request):
        if request.url.host == "qt.gtimg.cn":
            row = A_SAMPLE.replace("20261124093000", "--")
        else:
            row = SH.replace("15:34:59", "10:00:00")
        return httpx.Response(200, content=row.encode("gbk"))

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes([item])
        quote, = service.get_quotes([item])
        assert (quote["last"], quote["as_of"], quote["stale"]) == (1474.84, "2026-11-25T02:00:00Z", False)
        monkeypatch.setattr("app.quotes.utc_now", lambda: now.replace(second=4))
        assert service.get_quotes([item])[0]["stale"] is True


@pytest.mark.parametrize(("sina_time", "eastmoney_time", "expected_price", "expected_time", "stale", "host_count"), [
    ("2026-11-25,10:00:00", None, 1474.84, "2026-11-25T02:00:00Z", False, 2),
    ("2026-11-24,10:00:00", "2026-11-25T02:00:01Z", 1512, "2026-11-25T02:00:01Z", False, 3),
    ("2026-11-24,10:00:00", None, 1511, "2026-11-25T01:59:50Z", True, 4),
])
def test_old_tencent_trade_checks_next_sources_and_keeps_newest_cache(
    db, monkeypatch, sina_time, eastmoney_time, expected_price, expected_time, stale, host_count,
):
    now = parse_datetime("2026-11-25T02:00:03Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    monkeypatch.setattr("app.quotes.akshare_spacing.try_start", lambda: True)
    item = db.get_instrument("600519.SH")
    db.cache_quote({"instrument_id": item["id"], "last": 1511, "as_of": "2026-11-25T01:59:50Z", "delay_seconds": 5})
    with db.connect() as conn:
        conn.execute("UPDATE quotes_cache SET fetched_at='2026-11-25T01:59:51Z'")
    hosts = []

    def get(request):
        host = request.url.host
        hosts.append(host)
        if host == "qt.gtimg.cn":
            return httpx.Response(200, content=A_SAMPLE.encode("gbk"))
        if host == "hq.sinajs.cn":
            return httpx.Response(200, content=SH.replace("2026-11-25,15:34:59", sina_time).encode("gbk"))
        if host == "push2.eastmoney.com":
            # With no f86, the provider substitutes the receipt time for display.
            timestamp = int(parse_datetime(eastmoney_time).timestamp()) if eastmoney_time else None
            return httpx.Response(200, json={"data": {"f43": 151200, "f86": timestamp}})
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes([item])
        quote, = service.get_quotes([item])
    assert hosts == ["qt.gtimg.cn", "hq.sinajs.cn", "push2.eastmoney.com", "query1.finance.yahoo.com"][:host_count]
    assert (quote["last"], quote["as_of"], quote["stale"]) == (expected_price, expected_time, stale)
    if stale:
        assert quote["fetched_at"] == "2026-11-25T01:59:51Z"


@pytest.mark.parametrize(("second", "return_second", "price", "trade_second", "delay", "stale"), [
    (6, 6, 1512, "01", 5, False),  # Eastmoney is exactly within its delay; Sina is one second late.
    (7, 7, 1474.84, "02", 3, True),  # Both expired; Sina has the later trade.
    (6, 7, 1474.84, "02", 3, True),  # Eastmoney also expires during commit.
])
def test_source_selection_respects_each_feeds_delay(db, monkeypatch, second, return_second, price, trade_second, delay, stale):
    now = parse_datetime("2026-11-25T02:00:00Z").replace(second=second)
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    monkeypatch.setattr("app.quotes.akshare_spacing.try_start", lambda: True)
    item = db.get_instrument("600519.SH")
    eastmoney = {"f43": 151200, "f86": int(parse_datetime("2026-11-25T01:45:01Z").timestamp())}
    cache_quotes = db.cache_quotes

    def commit(*args, **kwargs):
        nonlocal now
        selected = cache_quotes(*args, **kwargs)
        now = now.replace(second=return_second)
        return selected

    monkeypatch.setattr(db, "cache_quotes", commit)

    def get(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200, content=A_SAMPLE.encode("gbk"))
        if request.url.host == "hq.sinajs.cn":
            return httpx.Response(200, content=SH.replace("15:34:59", "09:45:02").encode("gbk"))
        if request.url.host == "push2.eastmoney.com":
            return httpx.Response(200, json={"data": eastmoney})
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes([item])
        quote, = service.get_quotes([item])
    assert (quote["last"], quote["as_of"], quote["delay_seconds"], quote["stale"]) == (
        price, f"2026-11-25T01:45:{trade_second}Z", delay, stale,
    )


def test_all_stale_sources_keep_newest_dated_trade_across_refreshes(db, monkeypatch):
    now = parse_datetime("2026-11-25T02:00:03Z")
    monkeypatch.setattr("app.quotes.utc_now", lambda: now)
    monkeypatch.setattr("app.db.utc_now", lambda: now)
    monkeypatch.setattr("app.quotes.akshare_spacing.try_start", lambda: True)
    item = db.get_instrument("600519.SH")
    sina_row = SH.replace("2026-11-25,15:34:59", "2026-11-24,15:00:00")

    def get(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200, content=A_SAMPLE.encode("gbk"))
        if request.url.host == "hq.sinajs.cn":
            return httpx.Response(200, content=sina_row.encode("gbk"))
        if request.url.host == "push2.eastmoney.com":
            return httpx.Response(200, json={"data": {"f43": 151200}})
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        service.refresh_quotes([item])
        first, = service.get_quotes([item])
        now = now.replace(minute=1)
        sina_row = ""
        service.refresh_quotes([item])
        second, = service.get_quotes([item])
    assert first == second
    assert (second["last"], second["as_of"], second["stale"]) == (1474.84, "2026-11-24T07:00:00Z", True)


def test_eastmoney_cooling_mid_watchlist_counts_only_real_failure(db, monkeypatch, caplog):
    for _ in range(4):
        db.record_source_error("eastmoney_quotes")
    monkeypatch.setattr("app.quotes.akshare_spacing.try_start", lambda: True)
    ids = ["00700.HK", "600519.SH", "300750.SZ"]
    instruments = db.get_instruments(ids)
    hosts = []

    def get(request):
        hosts.append(request.url.host)
        if request.url.host == "query1.finance.yahoo.com":
            return httpx.Response(200, json={"chart": {"result": [{"meta": {
                "regularMarketPrice": 15, "regularMarketTime": int(utc_now().timestamp()),
            }}]}})
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        service = QuoteService(db, client)
        items = [instruments[key] for key in ids]
        service.refresh_quotes(items)
        result = service.get_quotes(items)
    assert len(result) == 3
    assert hosts.count("push2.eastmoney.com") == 1
    assert hosts.count("query1.finance.yahoo.com") == 3
    assert sum("eastmoney_quotes" in record.getMessage() for record in caplog.records) == 1
    health = db.source_health()
    assert health["eastmoney_quotes"]["status"] == "cooling"
    assert health["eastmoney_quotes"]["error_count"] == 5
    assert health["sina_quotes"]["error_count"] == 1
    assert health["sina_quotes"]["last_error"] == "HTTP 503"
