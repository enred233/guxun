from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import akshare
import httpx
import pandas as pd
import pytest

from app import collectors
from app.eastmoney import EastmoneyCircuitOpen, EastmoneyClient


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_global_rate_limit_spaces_calls_by_at_least_three_seconds() -> None:
    clock = Clock()
    client = EastmoneyClient(clock=clock, sleeper=clock.sleep)
    assert client.call(lambda: "first") == "first"
    assert client.call(lambda: "second") == "second"
    assert clock.sleeps == [3.0]


def test_transport_timeouts_open_guard_with_ten_to_forty_minute_backoff() -> None:
    clock = Clock()
    client = EastmoneyClient(clock=clock, sleeper=clock.sleep)
    calls = 0

    def fail() -> None:
        nonlocal calls
        calls += 1
        raise TimeoutError("limited")

    with pytest.raises(TimeoutError, match="limited"):
        client.call(fail)
    assert client.open_until == 600
    with pytest.raises(EastmoneyCircuitOpen):
        client.call(lambda: "not called")
    assert calls == 1

    clock.now = 601
    with pytest.raises(TimeoutError):
        client.call(fail)
    assert client.open_until == 1801

    clock.now = 1802
    with pytest.raises(TimeoutError):
        client.call(fail)
    assert client.open_until == 4202

    clock.now = 4203
    with pytest.raises(TimeoutError):
        client.call(fail)
    assert client.open_until == 6603
    assert calls == 4


def test_success_resets_circuit_failure_history() -> None:
    clock = Clock()
    client = EastmoneyClient(clock=clock, sleeper=clock.sleep)
    with pytest.raises(TimeoutError):
        client.call(lambda: (_ for _ in ()).throw(TimeoutError("limited")))
    clock.now = 601
    assert client.call(lambda: "ok") == "ok"
    assert client.failures == 0
    assert client.open_until == 0


def test_individual_news_and_notices_share_circuit_and_skip_error_counts(db, monkeypatch) -> None:
    clock = Clock()
    client_type = httpx.Client
    breaker = EastmoneyClient(clock=clock, sleeper=clock.sleep)
    requests = []
    errors = []

    def stock_news(symbol):
        assert symbol == "600519"
        requests.append("news")
        if clock.now < 600:
            raise httpx.ConnectTimeout("fixture timeout")
        return pd.DataFrame()

    def notices(request):
        assert request.url.params["stock_list"] == "600519"
        requests.append("notices")
        return httpx.Response(200, json={"data": {"list": []}})

    monkeypatch.setattr(collectors, "eastmoney_client", breaker)
    monkeypatch.setattr(collectors, "PUBLIC_FEEDS", ())
    monkeypatch.setattr(collectors, "RSS_FEEDS", {})
    monkeypatch.setattr(collectors, "RUMOR_QUERIES", [])
    monkeypatch.setattr(akshare, "stock_news_em", stock_news)
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: client_type(
        transport=httpx.MockTransport(notices), **kwargs,
    ))

    watchlist = [{"instrument": db.get_instrument("600519.SH")}]
    stock_source = "东方财富个股新闻:600519"
    notice_source = "东方财富公告:600519"
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(collectors, "_executor", executor)
        _, successes = collectors.collect_news(watchlist, group="regular", record_error=errors.append)
        assert stock_source not in successes and notice_source not in successes
        assert requests == ["news"]
        assert errors == [stock_source]

        collectors.collect_news(watchlist, group="regular", record_error=errors.append)
        assert requests == ["news"]
        assert errors == [stock_source]

        clock.now = 600
        _, successes = collectors.collect_news(watchlist, group="regular", record_error=errors.append)
        assert stock_source in successes and notice_source in successes
        assert requests == ["news", "news", "notices"]
        assert errors == [stock_source]
