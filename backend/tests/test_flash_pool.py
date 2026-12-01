from datetime import timedelta
from secrets import token_urlsafe
from threading import Event, current_thread

import httpx
import pytest
from fastapi.testclient import TestClient
from stocknews_scoring import RawNews

from app import collectors
from app.eastmoney import EastmoneyCircuitOpen, EastmoneyClient, RequestSpacing
from app.flash_pool import FlashPool
from app.main import create_app
from app.timeutil import utc_now
from conftest import settings_for


@pytest.fixture
def health_client(db, tmp_path):
    settings = settings_for(tmp_path, token=token_urlsafe())
    with TestClient(create_app(settings, db=db, enable_background=False)) as client:
        client.headers["X-Api-Token"] = settings.api_token
        yield client


@pytest.mark.parametrize("blocked_count", [1, 3])
def test_stalled_workers_open_circuits_and_recover_while_old_calls_still_hang(
    health_client, monkeypatch, blocked_count,
):
    now = [0.]

    def clock():
        return now[0]

    started = utc_now()
    monkeypatch.setattr("app.db.utc_now", lambda: started + timedelta(seconds=now[0]))
    pool = FlashPool(timeout=0.25, clock=clock)
    names = list(collectors.FLASH_URLS)
    blocked = names[:blocked_count]
    spacing = RequestSpacing(clock=clock, sleeper=lambda _: None)
    clients = {name: EastmoneyClient(clock=clock, spacing=spacing) for name in names}
    calls = {name: 0 for name in names}
    release = Event()
    stalled = []
    titles = dict(zip(names, ["煤炭矿区安全检查", "航空法规修订", "卫星发射成功"]))

    def fetch(name):
        calls[name] += 1
        if name in blocked and calls[name] == 1:
            stalled.append(current_thread())
            release.wait()  # No timeout. Only test teardown can finish this call.
            raise RuntimeError("retired call")
        return [RawNews(name, titles[name], "", name, utc_now())]

    monkeypatch.setattr(collectors, "_flash_news", fetch)
    monkeypatch.setattr(collectors, "_flash_pool", pool)
    monkeypatch.setattr(collectors, "_flash_clients", clients)
    collect = health_client.app.state.ingestion.collect
    try:
        assert collect("fast")["added"] == len(names) - blocked_count
        response = health_client.get("/v1/server-info")
        assert response.status_code == 200
        health = response.json()["sources"]
        for name in blocked:
            assert health[name]["status"] == "cooling" and health[name]["last_error"] == "TimeoutError"
            assert health[name]["error_count"] == 1 and health[name]["last_success_at"] is None
        assert len(stalled) == blocked_count
        assert all(thread.daemon and thread.is_alive() for thread in stalled)

        now[0] = 599  # Several rounds can pass without re-queuing a cooling source.
        collect("fast")
        collect("fast")
        assert calls == {name: 1 if name in blocked else 3 for name in names}
        assert all(clients[name].failures == 1 for name in blocked)

        now[0] = 600
        assert collect("fast")["added"] == blocked_count
        assert all(thread.is_alive() for thread in stalled)
        health = health_client.get("/v1/server-info").json()["sources"]
        for name in names:
            assert health[name]["last_success_at"]
            assert health[name]["error_count"] == int(name in blocked)
        assert calls == {name: 2 if name in blocked else 4 for name in names}
    finally:
        release.set()
        for thread in stalled:
            thread.join(2)
    assert all(provider.failures == 0 for provider in clients.values())


def test_repeated_stalls_bound_live_calls_per_source_across_cooldowns():
    now = [0.]

    def clock():
        return now[0]

    pool = FlashPool(timeout=0.1, clock=clock)
    clients = {name: EastmoneyClient(clock=clock, sleeper=lambda _: None) for name in ("stalled", "healthy")}
    release = Event()
    blocked = []

    def fetch(name):
        if name == "stalled":
            blocked.append(current_thread())
            release.wait()
        return []

    try:
        for i, stamp in enumerate((0, 600, 1800, 4200, 6600)):
            now[0] = stamp
            results, failures = pool.start(clients, fetch).collect()
            assert results == {"healthy": []}
            assert set(failures) == ({"stalled"} if i < 2 else set())
            assert sum(t.is_alive() for t in blocked) == min(i + 1, 2)
    finally:
        release.set()
        for thread in blocked:
            thread.join(2)
    assert pool.start(clients, lambda _: []).collect() == ({"healthy": [], "stalled": []}, {})


def test_http_timeout_shares_eastmoney_circuit_before_submitting_again():
    now = [0.]

    def clock():
        return now[0]

    provider = EastmoneyClient(clock=clock, sleeper=lambda _: None)
    name = "东方财富全球快讯"
    clients = {name: provider}
    pool = FlashPool(clock=clock)
    calls = []

    def fetch(source):
        calls.append(source)
        if len(calls) == 1:
            raise httpx.ReadTimeout("upstream timeout")
        return []

    reports, failures = pool.start(clients, fetch).collect()
    assert reports == {} and isinstance(failures[name], httpx.ReadTimeout)
    with pytest.raises(EastmoneyCircuitOpen):
        provider.call(lambda: pytest.fail("regular Eastmoney call during cooldown"))
    assert pool.start(clients, fetch).collect() == ({}, {})
    assert calls == [name]
    now[0] = 600
    assert pool.start(clients, fetch).collect() == ({name: []}, {})
    assert calls == [name, name]
    assert provider.failures == 0
