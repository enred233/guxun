import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Event
from time import perf_counter
from unittest.mock import Mock

import httpx
import pytest
from stocknews_scoring import InstrumentRef, RawNews
from stocknews_scoring.weights import impact_score

from app.indices import INDEX_BY_ID
from app.quotes import parse_sina, parse_tencent
from app.timeutil import isoformat, parse_datetime
from test_news import score
from test_quotes import A_SAMPLE, HK_SAMPLE
from test_sina_quotes import SH


KEY = "600519.SH"
BEFORE = parse_datetime("2026-11-25T02:00:04.999Z")
AFTER = parse_datetime("2026-11-25T02:00:05.001Z")
TENCENT = A_SAMPLE.replace("20261124093000", "20261125094501").replace("~1500.10~", "~1512~").replace(
    "~10.10~0.68~", "~22~1.48~")
SINA = SH.replace("15:34:59", "09:45:02")


@pytest.fixture
def clock(monkeypatch):
    clock = Mock(return_value=BEFORE)
    for module in ("app.quotes", "app.db", "app.pipeline", "app.news_store"):
        monkeypatch.setattr(f"{module}.utc_now", clock)
    return clock


def earnings(service, published="2026-11-25T01:40:00Z", instrument=KEY):
    article = RawNews("earnings", "贵州茅台发布财报，净利润增长30%", "", "Reuters",
                      parse_datetime(published))
    service.news.add_many([article])
    result, = service._get_scorer().score_batch([article])
    # Recreate the review's stored baseline independently of the machine's date.
    parts = replace(result.breakdown, recency=.042)
    refs = [replace(ref, instrument_id=instrument) if ref.instrument_id == KEY else ref for ref in result.instruments]
    service.news.save_score(replace(result, breakdown=parts, instruments=refs,
                                    impact_score=impact_score(parts, has_instruments=True)))
    initial = service.news.get_news("earnings")
    assert (initial["impact_score"], initial["reaction_at"]) == (80.5, None)
    return initial


def narrow_refresh(db, monkeypatch):
    monkeypatch.setattr("app.pipeline.INDEX_BY_ID", {})
    monkeypatch.setattr(db, "list_watchlist", lambda: [{"instrument_id": KEY, "instrument": db.get_instrument(KEY)}])
    monkeypatch.setattr("app.quotes.akshare_spacing.try_start", lambda: True)


@pytest.fixture
def receive(client, clock, monkeypatch):
    """Replay a Tencent wire snapshot through the normal background refresh."""
    service = client.app.state.ingestion
    batch = {}
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: batch)
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())

    def refresh(key, local, volume, pct, *, processed=None, price=None):
        traded = parse_datetime(local + "+08:00")
        clock.return_value = parse_datetime(processed + "+08:00") if processed else traded + timedelta(seconds=1)
        fields = (HK_SAMPLE if key.endswith(".HK") else A_SAMPLE).split("~")
        fields[3:5] = [str(price if price is not None else 1490 * (1 + pct / 100)), "1490"]
        fields[6] = fields[36] = str(volume)
        fields[30] = local.translate(str.maketrans("", "", "-T:"))
        fields[31:33] = [str(1490 * pct / 100), str(pct)]
        batch.clear()
        batch.update(parse_tencent("~".join(fields)))
        service.refresh_quotes()
    return refresh


def score_alerts(client, since):
    response = client.get("/v1/news/alerts", params={"since": since, "min_impact": 82, "watchlist_only": False})
    response.raise_for_status()
    return [a["alert_reason"] for a in response.json()["items"]]


@pytest.mark.parametrize("key,indicative,match", [
    (KEY, "09:18:00", "09:25:00"), ("00700.HK", "09:10:00", "09:21:15"),
])
@pytest.mark.parametrize("previous_pct", [1.48, .10])
def test_zero_volume_open_only_real_auction_can_cross(client, clock, db, receive, key, indicative, match, previous_pct):
    service = client.app.state.ingestion
    clock.return_value = parse_datetime("2026-11-24T06:35:00Z")
    earnings(service, isoformat(clock()), key)
    receive(key, "2026-11-24T14:55:00", 9000, previous_pct)
    previous = service.news.get_news("earnings")
    last_quote, = db.quote_candidates([key])
    assert previous["impact_score"] == (84.1 if previous_pct == 1.48 else 80.7)
    since = isoformat(clock())
    receive(key, "2026-11-25T" + indicative, 0, 0)
    displayed, = db.quote_candidates([key])
    assert displayed["fetched_at"] == isoformat(clock())
    assert (displayed["last"], displayed["as_of"]) == (last_quote["last"], last_quote["as_of"])
    assert service.news.get_news("earnings") == previous
    assert score_alerts(client, since) == []
    receive(key, "2026-11-25T" + match, 50, 1.48)
    updated = service.news.get_news("earnings")
    assert updated["impact_score"] == 84.1
    assert json.loads(updated["reaction_trades_json"])[key] == isoformat(parse_datetime("2026-11-25T" + match + "+08:00"))
    assert score_alerts(client, since) == ([] if previous_pct == 1.48 else ["score_up"])
    since = isoformat(clock())
    receive(key, "2026-11-25T" + match, 50, 1.48, processed="2026-11-25T09:29:00")
    assert service.news.get_news("earnings") == updated
    assert score_alerts(client, since) == []


@pytest.mark.parametrize("first,published,repeat", [
    ("15:59:59", "16:02:00", "16:03:00"), ("11:29:59", "11:30:10", "11:30:20"),
])
def test_equal_cumulative_volume_after_publication_only_refreshes_display(client, db, clock, receive, first, published, repeat):
    key = "00700.HK"
    receive(key, "2026-11-25T" + first, 3200, 1.48)
    last_quote, = db.quote_candidates([key])
    clock.return_value = parse_datetime("2026-11-25T" + published + "+08:00")
    initial = earnings(client.app.state.ingestion, isoformat(clock()), key)
    db.init()
    receive(key, "2026-11-25T" + repeat, 3200, 1.48)
    displayed, = db.quote_candidates([key])
    assert displayed["fetched_at"] == isoformat(clock())
    assert displayed["as_of"] == last_quote["as_of"]
    assert client.app.state.news.get_news("earnings") == initial
    assert score_alerts(client, initial["published_at"]) == []


@pytest.mark.parametrize("key,first,snapshot,published,final", [
    pytest.param("00700.HK", "15:59:45", "16:03:00", "16:04:00", "16:08:35", id="00700-hk-closing-auction"),
    pytest.param(KEY, "11:29:45", "11:30:06", "12:30:00", "13:00:02", id="600519-lunch-reopen"),
    pytest.param(KEY, "14:56:43", "14:58:01", "14:59:00", "15:00:00", id="600519-closing-auction"),
])
@pytest.mark.parametrize("variant", ["replay", "first-seen-outside-session", "increment", "zero", "confirmed-earlier"])
def test_session_boundary_observed_volume(client, db, clock, receive, key, first, snapshot, published, final, variant):
    service = client.app.state.ingestion
    day = "2026-11-25T"
    # Tencent's raw volume field uses shares in HK and lots of 100 shares in Shanghai.
    if variant != "first-seen-outside-session":
        receive(key, day + first, 10200 if variant == "confirmed-earlier" else 10000, 1.48, price=1512.05)
    receive(key, day + snapshot, 10200, 1.48, price=1512.05)
    displayed, = db.quote_candidates([key])
    assert (displayed["volume"], displayed["last"]) == (10200 if key.endswith(".HK") else 1020000, 1512.05)
    clock.return_value = parse_datetime(day + published + "+08:00")
    initial = earnings(service, isoformat(clock()), key)
    if variant == "first-seen-outside-session":
        db.init()

    final_volume = {"increment": 10400, "zero": 0}.get(variant, 10200)
    receive(key, day + final, final_volume, 1.48, price=1512.05)
    updated = service.news.get_news("earnings")
    reasons = score_alerts(client, initial["published_at"])
    trades = json.loads(updated["reaction_trades_json"])
    if variant == "increment":
        stamp = isoformat(parse_datetime(day + final + "+08:00"))
        assert (updated["impact_score"], trades, reasons) == (84.1, {key: stamp}, ["score_up"])
        since = isoformat(clock())
        processed = datetime.fromisoformat(day + final) + timedelta(seconds=20)
        # Deliver the same wire snapshot again after the successful crossing.
        receive(key, day + final, final_volume, 1.48, price=1512.05,
                processed=processed.isoformat())
        assert service.news.get_news("earnings") == updated
        assert score_alerts(client, since) == []
    else:
        assert (updated["impact_score"], trades, reasons) == (80.5, {}, [])
        assert updated == initial


@pytest.mark.parametrize("key,first,published,snapshot,match,received", [
    pytest.param(KEY, "14:56:43", "14:59:00", "15:00:01", "15:00:00", "15:00:22", id="sh-close"),
    pytest.param("00700.HK", "15:59:45", "16:04:00", "16:10:01", "16:08:00", "16:10:22", id="hk-close"),
    pytest.param(KEY, "11:25:00", "11:29:00", "11:30:06", "11:29:58", "11:30:22", id="sh-before-lunch"),
])
@pytest.mark.parametrize("volume", [pytest.param(10400, id="increment"), pytest.param(10200, id="equal")])
def test_delayed_trade_after_off_session_snapshot(client, clock, receive, key, first, published, snapshot,
                                                  match, received, volume):
    service = client.app.state.ingestion
    day = "2026-11-25T"
    receive(key, day + first, 10000, 1.48, price=1512.05)
    clock.return_value = parse_datetime(day + published + "+08:00")
    initial = earnings(service, isoformat(clock()), key)
    since = initial["published_at"]
    receive(key, day + snapshot, 10200, 1.48, price=1512.05)
    assert service.news.get_news("earnings") == initial
    assert score_alerts(client, since) == []

    receive(key, day + match, volume, 1.48, price=1512.05, processed=day + received)
    updated = service.news.get_news("earnings")
    if volume == 10200:
        assert updated == initial
        assert score_alerts(client, since) == []
        return

    stamp = isoformat(parse_datetime(day + match + "+08:00"))
    assert (updated["impact_score"], json.loads(updated["reaction_trades_json"]), score_alerts(client, since)) == (
        84.1, {key: stamp}, ["score_up"])
    crossed_at = isoformat(clock())
    replayed = datetime.fromisoformat(day + received) + timedelta(seconds=20)
    receive(key, day + match, volume, 1.48, price=1512.05, processed=replayed.isoformat())
    assert service.news.get_news("earnings") == updated
    assert score_alerts(client, crossed_at) == []
    assert score_alerts(client, since) == ["score_up"]


def test_delayed_auction_with_persisted_off_session_watermark(client, clock, db, receive):
    service = client.app.state.ingestion
    clock.return_value = parse_datetime("2026-11-25T14:59:00+08:00")
    initial = earnings(service, isoformat(clock()))
    receive(KEY, "2026-11-25T15:00:01", 10200, 1.48)
    db.init()  # This persisted row also occurs on upgrade from e67a431.
    receive(KEY, "2026-11-25T15:00:00", 10400, 1.48, processed="2026-11-25T15:00:22")
    updated = service.news.get_news("earnings")
    assert (updated["impact_score"], json.loads(updated["reaction_trades_json"]),
            score_alerts(client, initial["published_at"])) == (84.1, {KEY: "2026-11-25T07:00:00Z"}, ["score_up"])


def test_off_session_snapshot_preserves_last_in_session_trade_time(client, receive):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-25T11:29:59", 10000, 1.48)
    receive(KEY, "2026-11-25T11:30:06", 10200, 1.48)
    # Initial scoring finished after both receipts, so the news has no consumed trade yet.
    initial = earnings(service, "2026-11-25T03:29:00Z")
    receive(KEY, "2026-11-25T11:29:58", 10400, 1.48, processed="2026-11-25T11:30:22")
    assert service.news.get_news("earnings") == initial
    assert score_alerts(client, initial["published_at"]) == []


def test_lunch_volume_survives_lower_and_zero_reports_and_source_switch(client, db, clock, receive, monkeypatch):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-25T11:30:06", 10200, 1.48, price=1512.05)
    receive(KEY, "2026-11-25T11:31:00", 10000, 1.48, price=1512.05)
    receive(KEY, "2026-11-25T11:32:00", 0, 1.48, price=1512.05)
    clock.return_value = parse_datetime("2026-11-25T12:30:00+08:00")
    initial = earnings(service, isoformat(clock()))
    db.init()
    clock.return_value = parse_datetime("2026-11-25T13:00:03+08:00")
    fields = SH.split(",")
    fields[2:4] = ["1490", "1512.05"]
    fields[8:10] = ["1020000", "18500000000"]
    fields[31] = "13:00:02"
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: parse_sina(",".join(fields).encode("gbk")))
    service.refresh_quotes()
    assert {q["source"] for q in db.quote_candidates([KEY])} == {"sina", "tencent"}
    assert (service.news.get_news("earnings"), score_alerts(client, initial["published_at"])) == (initial, [])


def test_premarket_volume_and_opening_match_share_exchange_date(client, clock, receive):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-24T14:55:00", 20000, 1.48)
    receive(KEY, "2026-11-25T07:59:59", 100, 1.48)  # Still Nov 24 in UTC.
    clock.return_value = parse_datetime("2026-11-25T09:00:00+08:00")
    initial = earnings(service, isoformat(clock()))
    receive(KEY, "2026-11-25T09:25:00", 100, 1.48)
    assert (service.news.get_news("earnings"), score_alerts(client, initial["published_at"])) == (initial, [])
    receive(KEY, "2026-11-25T09:30:00", 110, 1.48)
    assert service.news.get_news("earnings")["impact_score"] == 84.1
    assert score_alerts(client, initial["published_at"]) == ["score_up"]


def test_same_trade_replayed_after_initial_score_cannot_cross(client, clock, receive):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-25T09:59:30", 10200, 1.48)
    clock.return_value = parse_datetime("2026-11-25T09:59:35+08:00")
    initial = earnings(service, "2026-11-25T01:59:15Z")
    receive(KEY, "2026-11-25T09:59:30", 10200, 1.48, processed="2026-11-25T09:59:51")
    assert (service.news.get_news("earnings"), score_alerts(client, initial["published_at"])) == (initial, [])


def test_late_lunch_snapshot_remembers_volume_without_rewinding_time(client, clock, receive):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-25T11:30:10", 10100, 1.48)
    receive(KEY, "2026-11-25T11:30:06", 10200, 1.48, processed="2026-11-25T11:30:12")
    clock.return_value = parse_datetime("2026-11-25T12:30:00+08:00")
    initial = earnings(service, isoformat(clock()))
    receive(KEY, "2026-11-25T13:00:02", 10200, 1.48)
    assert (service.news.get_news("earnings"), score_alerts(client, initial["published_at"])) == (initial, [])


def test_upgrade_remembers_cached_lunch_volume_before_first_refresh(client, db, clock, receive):
    service = client.app.state.ingestion
    receive(KEY, "2026-11-25T11:29:45", 10000, 1.48)
    receive(KEY, "2026-11-25T11:30:06", 10200, 1.48)
    with db.connect() as conn:
        # Recreate 25f8107: the display cache knows the lunch total, the volume table does not.
        conn.execute("UPDATE quote_trade_volumes SET trade_time=?,volume=? WHERE instrument_id=?",
                     ("2026-11-25T03:29:45.000000+00:00", 1000000, KEY))
        conn.execute("DELETE FROM meta WHERE key='all_quote_observations_v1'")
    clock.return_value = parse_datetime("2026-11-25T12:30:00+08:00")
    initial = earnings(service, isoformat(clock()))
    db.init()
    db.init()
    receive(KEY, "2026-11-25T13:00:02", 10200, 1.48)
    assert (service.news.get_news("earnings"), score_alerts(client, initial["published_at"])) == (initial, [])


@pytest.mark.parametrize("volume", [0, None, 300, 270])
def test_regular_trade_requires_increasing_cumulative_volume(client, receive, volume):
    service = client.app.state.ingestion
    earnings(service)
    receive(KEY, "2026-11-25T09:59:59", 300, 1.48)
    high = service.news.get_news("earnings")
    receive(KEY, "2026-11-25T10:00:19", volume, .1)
    assert service.news.get_news("earnings") == high
    receive(KEY, "2026-11-25T10:00:39", 300, .1)
    assert service.news.get_news("earnings") == high
    receive(KEY, "2026-11-25T10:00:59", 310, .1)
    assert service.news.get_news("earnings")["impact_score"] == 80.7


def test_upgrade_accepts_later_trade_before_old_processing_time(client, db, clock, receive):
    service = client.app.state.ingestion
    earnings(service)
    receive(KEY, "2026-11-25T09:48:00", 300, .1, processed="2026-11-25T10:00:00")
    assert service.news.get_news("earnings")["impact_score"] == 80.7
    with db.connect() as conn:
        # Recreate the pre-watermark schema: only the reaction's processing time survived.
        conn.execute("ALTER TABLE news DROP COLUMN reaction_trades_json")
        conn.execute("DROP TABLE quote_trade_volumes")
    db.init()
    db.init()
    migrated = service.news.get_news("earnings")
    receive(KEY, "2026-11-25T09:58:00", 400, 1.48, processed="2026-11-25T10:00:20")
    updated = service.news.get_news("earnings")
    assert (updated["impact_score"], score_alerts(client, migrated["reaction_at"])) == (84.1, ["score_up"])
    assert json.loads(migrated["reaction_trades_json"]) == {}
    assert json.loads(updated["reaction_trades_json"]) == {KEY: "2026-11-25T01:58:00Z"}
    receive(KEY, "2026-11-25T09:58:00", 400, .1, processed="2026-11-25T10:00:40")
    assert service.news.get_news("earnings") == updated
    assert score_alerts(client, updated["reaction_at"]) == []


def test_refresh_128_reactions_publishes_ranking_under_three_seconds(client, db, clock, monkeypatch, record_property):
    service = client.app.state.ingestion
    template = earnings(service)
    with db.connect() as conn:
        columns = list(template)
        sql = f"INSERT INTO news ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})"
        for index in range(1, 2201):
            row = dict(template, id=f"bench-{index}", instruments_json=template["instruments_json"] if index < 128 else "[]")
            conn.execute(sql, tuple(row[c] for c in columns))
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: parse_tencent(TENCENT))
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())
    start = perf_counter()
    service.refresh_quotes()
    elapsed = perf_counter() - start
    record_property("refresh_seconds", elapsed)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM news WHERE impact_score=84.1").fetchone()[0] == 128
    page = client.get("/v1/news", params={"min_impact": 82, "limit": 100}).json()
    assert len(page["items"]) == 100
    tail = client.get("/v1/news", params={"min_impact": 82, "limit": 100, "cursor": page["next_cursor"]}).json()
    assert len(tail["items"]) == 28
    assert elapsed < 3, f"complete refresh took {elapsed:.3f}s"
    with db.connect() as conn:
        # Every rescored article has its original ranking row and one new row.
        # The other 2,073 articles still occupy one row each.
        counts = conn.execute("""SELECT n.impact_score,count(*) FROM news_rank_rows r
            JOIN news n ON n.id=r.id GROUP BY n.impact_score""")
        assert dict(counts) == {80.5: 2073, 84.1: 256}


def test_cache_keeps_later_trade_across_timestamp_formats(db):
    latest = {"instrument_id": KEY, "source": "tencent", "last": 1512, "as_of": "2026-11-25T01:59:59Z"}
    db.cache_quote(latest)
    saved = db.quote_candidates([KEY])
    db.cache_quote({**latest, "last": 1491.49, "as_of": "2026-11-25T09:59:58+08:00"})
    assert db.quote_candidates([KEY]) == saved


@pytest.mark.parametrize("newer", [False, True], ids=["out-of-order-and-replay", "new-trades"])
@pytest.mark.parametrize("middle_source", ["tencent", "sina"])
def test_reaction_trade_order_and_alert_replay(client, db, clock, monkeypatch, newer, middle_source):
    service = client.app.state.ingestion
    narrow_refresh(db, monkeypatch)
    earnings(service)
    high = {"instrument_id": KEY, "as_of": "2026-11-25T01:59:59Z", "last": 1512, "change_pct": 1.48, "volume": 100}
    low = {**high, "as_of": "2026-11-25T02:00:18Z" if newer else "2026-11-25T01:59:58Z",
           "last": 1491.49, "change_pct": .10, "volume": 200 if newer else 90}
    final = {**high, "as_of": "2026-11-25T02:00:38Z", "volume": 300} if newer else high
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {KEY: trade} if source == "tencent" else {})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {KEY: trade} if source == "sina" else {})
    observations = []
    for i, (trade, source) in enumerate(((high, "tencent"), (low, middle_source), (final, "tencent"))):
        clock.return_value = BEFORE + timedelta(seconds=i * 20)
        service.refresh_quotes()
        row = service.news.get_news("earnings")
        quote, = client.get("/v1/quotes", params={"instrument_ids": KEY}).json()["items"]
        alerts = client.get("/v1/news/alerts", params={
            "since": isoformat(clock() - timedelta(seconds=1)), "min_impact": 82}).json()["items"]
        observations.append((quote["last"], row["impact_score"], row["reaction_at"], [a["alert_reason"] for a in alerts]))
    first = (1512, 84.1, isoformat(BEFORE), ["score_up"])
    expected = [first, (*first[:3], []), (*first[:3], [])]
    if newer:
        expected = [first, (1491.49, 80.7, isoformat(BEFORE + timedelta(seconds=20)), []),
                    (1512, 84.1, isoformat(BEFORE + timedelta(seconds=40)), ["score_up"])]
    assert observations == expected


def test_reaction_watermarks_are_per_symbol_and_alert_trade_times_are_per_news(client, clock, monkeypatch):
    service = client.app.state.ingestion
    result = service.news.score_from_row(earnings(service))
    ref, = result.instruments
    other = "000001.SZ"
    service.news.save_score(replace(result, instruments=[ref, replace(ref, instrument_id=other)]))
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {key: quote})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())
    rounds = [
        (KEY, "01:59:59", 1.48, 84.1, ["score_up"]),
        (KEY, "02:00:18", .10, 80.7, []),
        (other, "01:59:59", 1.48, 84.1, []),  # First trade for this symbol, same alert identity.
        (KEY, "02:00:20", 1.48, 84.1, []),   # Same score still consumes this trade.
        (KEY, "02:00:19", .10, 84.1, []),
    ]
    for i, (key, stamp, pct, expected, reasons) in enumerate(rounds):
        clock.return_value = BEFORE + timedelta(seconds=20 * i)
        quote = {"instrument_id": key, "as_of": f"2026-11-25T{stamp}Z", "last": 1500, "change_pct": pct, "volume": 100 + i}
        service.refresh_quotes()
        assert service.news.get_news("earnings")["impact_score"] == expected
        alerts = client.get("/v1/news/alerts", params={
            "since": isoformat(clock() - timedelta(seconds=1)), "min_impact": 82}).json()["items"]
        assert [item["alert_reason"] for item in alerts] == reasons


@pytest.mark.parametrize("instrument,local,eligible", [
    (KEY, "09:25:00", True), (KEY, "09:30:00", True), (KEY, "15:00:00", True),
    (KEY, "09:14:59", False), (KEY, "15:00:01", False),
    ("000001.SZ", "09:25:00", True), ("000001.SZ", "15:00:00", True),
    ("00700.HK", "09:21:00", True), ("00700.HK", "16:00:00", True),
    ("00700.HK", "16:09:00", True), ("00700.HK", "16:10:01", False),
    (KEY, "09:18:00", False), (KEY, "14:58:00", False),
    ("00700.HK", "09:10:00", False), ("00700.HK", "16:03:00", False),
])
def test_auction_trades_update_reaction_and_alert(client, db, clock, monkeypatch, instrument, local, eligible):
    service = client.app.state.ingestion
    traded = parse_datetime(f"2026-11-25T{local}+08:00")
    clock.return_value = traded + timedelta(seconds=2)
    earnings(service, "2026-11-25T01:10:00Z", instrument)
    quote = {"instrument_id": instrument, "last": 1512, "change_pct": 1.48, "as_of": isoformat(traded), "volume": 100}
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {instrument: quote})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())
    service.refresh_quotes()
    displayed, = client.get("/v1/quotes", params={"instrument_ids": instrument}).json()["items"]
    assert displayed["stale"] is False
    updated = service.news.get_news("earnings")
    alerts = client.get("/v1/news/alerts", params={
        "since": isoformat(traded), "min_impact": 82, "watchlist_only": False}).json()["items"]
    assert (updated["impact_score"], updated["reaction_at"], [a["alert_reason"] for a in alerts]) == (
        (84.1, isoformat(clock()), ["score_up"]) if eligible else (80.5, None, []))


def test_hk_half_day_random_close_requires_a_match(client, clock, receive):
    service = client.app.state.ingestion
    clock.return_value = parse_datetime("2026-12-24T04:02:00Z")
    initial = earnings(service, isoformat(clock()), "00700.HK")
    receive("00700.HK", "2026-12-24T12:03:00", 3200, 1.48)
    assert service.news.get_news("earnings") == initial
    receive("00700.HK", "2026-12-24T12:09:53", 3250, 1.48)
    updated = service.news.get_news("earnings")
    assert updated["impact_score"] == 84.1
    assert score_alerts(client, initial["published_at"]) == ["score_up"]
    receive("00700.HK", "2026-12-24T12:10:01", 3300, .1)
    assert service.news.get_news("earnings") == updated


@pytest.mark.parametrize("first", ["tencent", "sina"])
@pytest.mark.parametrize("endpoint", ["/v1/news/earnings", "/v1/news?sort=time"])
def test_all_four_503_during_news_read_never_score_old_cache(client, db, clock, monkeypatch, first, endpoint):
    narrow_refresh(db, monkeypatch)
    service = client.app.state.ingestion
    hosts = []
    fetching, resume = Event(), Event()

    def handle(request):
        host = request.url.host
        hosts.append(host)
        if source == "outage" and host == "qt.gtimg.cn":
            fetching.set()
            assert resume.wait(5)
        if (host, source) == ("qt.gtimg.cn", "tencent"):
            return httpx.Response(200, content=TENCENT.encode("gbk"))
        if (host, source) == ("qt.gtimg.cn", "recovery"):
            row = TENCENT.replace("25094501", "25100003").replace("~12345~", "~47500~")
            return httpx.Response(200, content=row.encode("gbk"))
        if (host, source) == ("hq.sinajs.cn", "sina"):
            return httpx.Response(200, content=SINA.encode("gbk"))
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handle)) as feed:
        monkeypatch.setattr(service.quotes, "client", feed)
        for source in (first, "sina" if first == "tencent" else "tencent"):
            service.refresh_quotes()
        initial = earnings(service)
        rows = db.quote_candidates([KEY])
        assert {q["source"] for q in rows} == {"tencent", "sina"}
        assert service.quotes.get_quotes([db.get_instrument(KEY)])[0]["last"] == 1474.84
        hosts.clear()
        source = "outage"
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(service.refresh_quotes)
            try:
                assert fetching.wait(5)
                clock.return_value = AFTER
                response = client.get(endpoint)
                assert response.status_code == 200
                card = response.json() if endpoint.endswith("earnings") else response.json()["items"][0]
                assert card["instruments"][0]["change_pct"] == 1.48
                assert db.quote_candidates([KEY]) == rows
            finally:
                resume.set()
            future.result(timeout=5)
        assert hosts == ["qt.gtimg.cn", "hq.sinajs.cn", "push2.eastmoney.com", "query1.finance.yahoo.com"]
        assert service.news.get_news("earnings") == initial
        params = {"min_impact": 82, "since": "2026-11-25T01:59:00Z"}
        assert client.get("/v1/news/alerts", params=params).json()["items"] == []
        assert all(q["refresh_failed"] and q["fetched_at"] == isoformat(BEFORE) for q in db.quote_candidates([KEY]))

        # The first new trade actually received after recovery earns a reaction.
        source = "recovery"
        service.refresh_quotes()
        updated = service.news.get_news("earnings")
        assert (updated["impact_score"], updated["reaction_at"], updated["scored_at"]) == (
            84.1, isoformat(AFTER), initial["scored_at"])
        assert json.loads(updated["score_breakdown_json"])["reaction"] == pytest.approx(.296)
        alert, = client.get("/v1/news/alerts", params=params).json()["items"]
        assert alert["alert_reason"] == "score_up"


@pytest.mark.parametrize("existing", [False, True])
def test_readers_see_only_committed_refresh_across_expiry(client, db, clock, monkeypatch, existing):
    service = client.app.state.ingestion
    earnings(service)
    item = db.get_instrument(KEY)
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: pytest.fail("HTTP read contacted upstream"))
    sina = {"instrument_id": KEY, "last": 1474.84, "as_of": "2026-11-25T01:45:02Z", "change_pct": 1.02,
            "source": "sina", "delay_seconds": 3}
    if existing:
        db.cache_quotes([sina, {**sina, "instrument_id": "000001.SH"}])
    clock.return_value = BEFORE
    assert client.get("/v1/market-mood").json()["markets"][0]["change_pct"] == (1.02 if existing else None)
    latest = {**sina, "source": "tencent", "as_of": "2026-11-25T01:59:59Z", "delay_seconds": 5, "last": 1513}
    with db.connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO quotes_cache(instrument_id,source,payload_json,fetched_at) VALUES(?,?,?,?)",
                       (KEY, "tencent", json.dumps(latest), isoformat(BEFORE)))
        clock.return_value = AFTER
        start = perf_counter()
        for url, field in [("/v1/quotes?instrument_ids=" + KEY, "items"), ("/v1/watchlist/quotes", "items"),
                           ("/v1/market-overview", "indices")]:
            response = client.get(url)
            assert response.status_code == 200
            result = response.json()[field]
            assert [(q["last"], q["stale"]) for q in result] == ([(1474.84, True)] if existing else [])
        for url in ("/v1/news/earnings", "/v1/news?sort=time", "/v1/news"):
            response = client.get(url)
            assert response.status_code == 200
            card = response.json() if url.endswith("earnings") else response.json()["items"][0]
            assert card["instruments"][0]["change_pct"] is None
        mood = client.get("/v1/market-mood")
        assert mood.status_code == 200 and mood.json()["markets"][0]["change_pct"] is None
        assert perf_counter() - start < 2
    quote, = service.quotes.get_quotes([item])
    assert (quote["last"], quote["stale"]) == (1513, False)
    assert service.news.get_news("earnings")["reaction_at"] is None


@pytest.mark.parametrize("reply", ["expired", "unavailable", "fresh"])
def test_only_actual_trade_can_score_even_when_disk_has_later_trade(client, db, clock, monkeypatch, reply):
    narrow_refresh(db, monkeypatch)
    service = client.app.state.ingestion
    initial = earnings(service)
    db.cache_quote({"instrument_id": KEY, "source": "tencent", "as_of": "2026-11-25T01:59:59Z",
                    "delay_seconds": 5, "last": 1513, "change_pct": 2.0})

    def handle(request):
        if request.url.host == "qt.gtimg.cn" and reply != "unavailable":
            row = TENCENT if reply == "fresh" else A_SAMPLE
            return httpx.Response(200, content=row.encode("gbk"))
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handle)) as feed:
        monkeypatch.setattr(service.quotes, "client", feed)
        service.refresh_quotes()
    assert service.quotes.get_quotes([db.get_instrument(KEY)])[0]["last"] == 1513
    updated = service.news.get_news("earnings")
    if reply == "fresh":
        assert updated["impact_score"] == 84.1
        assert json.loads(updated["score_breakdown_json"])["reaction"] == pytest.approx(.296)
    else:
        assert updated == initial


def test_refresh_universe_includes_news_refs_hints_watchlist_and_indices(client, db, monkeypatch, clock):
    service = client.app.state.ingestion
    for key in ("000001.SZ", "AAPL.US", "TSLA.US"):
        db.remove_watchlist(key)
    rows = [RawNews("ref", "银行披露新任董事", "", "Reuters", BEFORE),
            RawNews("hint", "公司发布半年报", "", "Reuters", BEFORE, instrument_hints=["AAPL.US"]),
            RawNews("old", "汽车企业公告", "", "Reuters", BEFORE - timedelta(hours=25), instrument_hints=["TSLA.US"])]
    service.news.add_many(rows)
    service.news.save_score(replace(score("ref", 80), instruments=[InstrumentRef("000001.SZ", 1)]))
    refresh = Mock(return_value={})
    monkeypatch.setattr(service.quotes, "refresh_quotes", refresh)
    monkeypatch.setattr(service.quotes, "get_quotes", lambda *_: pytest.fail("score poll read quotes"))
    service.refresh_quotes()
    keys = [item["id"] for item in refresh.call_args.args[0]]
    expected = {"000001.SZ", "AAPL.US"} | INDEX_BY_ID.keys() | {item["instrument_id"] for item in db.list_watchlist()}
    assert len(keys) == len(set(keys)) and set(keys) == expected
    service.process_scores()
    refresh.assert_called_once()


def test_ranked_news_can_start_and_resume_pagination_during_quote_write(client, db, monkeypatch, clock):
    service = client.app.state.ingestion
    earnings(service)
    second = RawNews("other", "苹果公司任命董事", "", "Reuters", BEFORE)
    service.news.add_many([second])
    service.news.save_score(score(second.id, 65))
    connect = db.connect

    @contextmanager
    def reader():
        with connect() as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    with connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(db, "connect", reader)
        first = client.get("/v1/news", params={"limit": 1})
        assert first.status_code == 200
        cursor = first.json()["next_cursor"]
        assert cursor
        following = client.get("/v1/news", params={"limit": 1, "cursor": cursor})
        assert following.status_code == 200
        assert {page.json()["items"][0]["id"] for page in (first, following)} == {"earnings", "other"}


def test_reaction_only_for_regular_trades_after_each_publication(client, monkeypatch, clock):
    service = client.app.state.ingestion
    clock.return_value = parse_datetime("2026-11-25T14:21:00Z")
    for key, minute in (("early", 15), ("late", 30)):
        service.news.add_many([RawNews(key, "英伟达公布财报" if key == "early" else "苹果任命新董事", "",
                                      "Reuters", clock().replace(minute=minute))])
        service.news.save_score(replace(score(key, 64.6), model_version="heuristic-v3",
                                        instruments=[InstrumentRef("NVDA.US", 1), InstrumentRef("AAPL.US", 1)]))
    initial = {key: service.news.get_news(key) for key in ("early", "late")}
    trade = {"instrument_id": "NVDA.US", "last": 105, "change_pct": 3, "delay_seconds": 15, "volume": 100}
    second = {**trade, "instrument_id": "AAPL.US", "change_pct": 5}
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {"NVDA.US": trade, "AAPL.US": second})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())
    for now, stamp in [("14:21", "14:20"), ("14:32", "14:20"), ("14:32", "14:33"), ("14:32", "14:15")]:
        clock.return_value = parse_datetime("2026-11-25T" + now + ":00Z")
        trade["as_of"] = "2026-11-25T" + stamp + ":00Z"
        second.update(as_of=isoformat(clock()), stale=True)
        service.refresh_quotes()
        assert {key: service.news.get_news(key) for key in initial} == initial
    trade.update(as_of="2026-11-25T14:30:00Z", volume=150)
    service.refresh_quotes()
    updated = service.news.get_news("early")
    assert json.loads(updated["score_breakdown_json"])["reaction"] == .6
    assert updated["scored_at"] == initial["early"]["scored_at"] and updated["reaction_at"] == isoformat(clock())
    assert service.news.get_news("late") == initial["late"]
    clock.return_value = parse_datetime("2026-11-25T21:03:00Z")
    trade.update(as_of="2026-11-25T21:01:00Z", change_pct=-2, volume=200)
    service.refresh_quotes()
    assert service.news.get_news("early") == updated
    assert service.news.get_news("late") == initial["late"]


@pytest.mark.parametrize("phase", ["quote", "reaction"])
def test_receipt_expires_while_waiting_for_writer(client, db, monkeypatch, clock, phase):
    service = client.app.state.ingestion
    initial = earnings(service)
    quote = {"instrument_id": KEY, "source": "sina", "as_of": "2026-11-25T01:45:02Z",
             "last": 1474.84, "change_pct": 1.02, "volume": 200, "delay_seconds": 3}
    db.cache_quote({**quote, "source": "tencent", "as_of": "2026-11-25T01:45:01Z",
                    "last": 1512, "change_pct": 1.48, "delay_seconds": 5})
    monkeypatch.setattr(service.quotes, "_tencent", lambda _: {})
    monkeypatch.setattr(service.quotes, "_sina", lambda _: {KEY: quote})
    monkeypatch.setattr(service.quotes, "_fallback_quotes", lambda *_: ())
    ready, proceed, waiting = Event(), Event(), Event()
    cache = db.cache_quotes
    connect = db.connect

    def pause():
        ready.set()
        assert proceed.wait(5)

    def persist(*args, **kwargs):
        if phase == "quote":
            pause()
        trades = cache(*args, **kwargs)
        if phase == "reaction":
            pause()
        return trades

    @contextmanager
    def traced():
        with connect() as conn:
            conn.set_trace_callback(lambda sql: waiting.set() if proceed.is_set() and sql == "BEGIN IMMEDIATE" else None)
            yield conn

    monkeypatch.setattr(db, "cache_quotes", persist)
    monkeypatch.setattr(db, "connect", traced)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.refresh_quotes)
        try:
            assert ready.wait(5)
            with connect() as lock:
                lock.execute("BEGIN IMMEDIATE")
                proceed.set()
                assert waiting.wait(5)
                clock.return_value = AFTER
        finally:
            proceed.set()
        future.result(timeout=5)
    assert service.news.get_news("earnings") == initial
    displayed, = service.quotes.get_quotes([db.get_instrument(KEY)])
    assert (displayed["last"], displayed["stale"]) == (1512, False)


@pytest.mark.parametrize("first", ["sina", "tencent"])
def test_read_selects_by_each_sources_deadline_without_refresh(client, db, clock, first):
    service = client.app.state.quotes
    sina = {"instrument_id": KEY, "source": "sina", "as_of": "2026-11-25T01:45:02Z",
            "last": 1474.84, "delay_seconds": 3}
    tencent = {**sina, "source": "tencent", "as_of": "2026-11-25T01:45:01Z", "last": 1512, "delay_seconds": 5}
    db.cache_quotes([sina, tencent] if first == "sina" else [tencent, sina])
    rows = db.quote_candidates([KEY])
    for stamp, price, stale in [("05", 1474.84, False), ("05.000001", 1512, False),
                                ("06", 1512, False), ("06.000001", 1474.84, True)]:
        clock.return_value = parse_datetime("2026-11-25T02:00:" + stamp + "Z")
        q, = service.get_quotes([db.get_instrument(KEY)])
        assert (q["last"], q["stale"]) == (price, stale)
    assert db.quote_candidates([KEY]) == rows


def test_reaction_uses_still_live_fallback_from_same_round(client, db, clock, monkeypatch):
    narrow_refresh(db, monkeypatch)
    service = client.app.state.ingestion
    earnings(service)
    success = db.record_source_success

    def after_receipt(name, **kwargs):
        success(name, **kwargs)
        if name == "sina_quotes":
            clock.return_value = AFTER

    def handle(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(503)
        if request.url.host == "hq.sinajs.cn":
            return httpx.Response(200, content=SINA.encode("gbk"))
        assert request.url.host == "push2.eastmoney.com"
        stamp = int(parse_datetime("2026-11-25T01:45:01Z").timestamp())
        return httpx.Response(200, json={"data": {"f43": 151200, "f86": stamp, "f170": 148, "f47": 12345}})

    monkeypatch.setattr(db, "record_source_success", after_receipt)
    with httpx.Client(transport=httpx.MockTransport(handle)) as feed:
        monkeypatch.setattr(service.quotes, "client", feed)
        service.refresh_quotes()
    updated = service.news.get_news("earnings")
    assert (updated["impact_score"], updated["reaction_at"]) == (84.1, isoformat(AFTER))
    assert {q["source"]: q["fetched_at"] for q in db.quote_candidates([KEY])} == {
        "sina": isoformat(BEFORE), "eastmoney": isoformat(AFTER)}
