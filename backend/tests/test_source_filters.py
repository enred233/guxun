from concurrent.futures import Future
from unittest.mock import Mock

import pytest

from app import collectors
from app.config import get_settings
from app.main import create_app
from app.pipeline import BackendScheduler, IngestionService


GROUP_FLAGS = {
    "fast": "ENABLE_CN_FLASH_FEEDS",
    "regular": "ENABLE_GLOBAL_RSS_FEEDS",
    "community": "ENABLE_COMMUNITY_FEEDS",
}


@pytest.fixture
def source_env(monkeypatch):
    with monkeypatch.context() as env:
        for name in (*GROUP_FLAGS.values(), "DISABLED_NEWS_SOURCES", "DISABLED_QUOTE_PROVIDERS"):
            env.delenv(name, raising=False)
        get_settings.cache_clear()
        yield env
    get_settings.cache_clear()


def test_sources_are_enabled_by_default(db, source_env):
    settings = get_settings()
    assert settings.enabled_ingest_intervals == settings.ingest_intervals
    assert settings.disabled_news_sources == settings.disabled_quote_providers == frozenset()
    assert all(settings.quote_provider_enabled(name) for name in ("sina", "eastmoney", "yahoo", "tencent", "finnhub"))

    sources = collectors.configured_news_sources(db.list_watchlist(), "fixture", settings=settings)
    assert {*collectors.FLASH_URLS, *collectors.RSS_FEEDS, *(feed.name for feed in collectors.PUBLIC_FEEDS)} <= sources
    for prefix in ("东方财富个股新闻:", "东方财富公告:", "Google News:", "Yahoo Finance:", "Finnhub:"):
        assert any(name.startswith(prefix) for name in sources)


@pytest.mark.parametrize(
    "value,enabled",
    [
        ("1", True), ("TRUE", True), ("YeS", True), ("On", True), ("", True), (" \t", True),
        ("0", False), ("FALSE", False), ("No", False), ("Off", False),
    ],
)
def test_enable_flags_parse_boolean_values(value, enabled, source_env):
    for flag in GROUP_FLAGS.values():
        source_env.setenv(flag, f" {value} ")
    assert set(get_settings().enabled_ingest_intervals) == (set(GROUP_FLAGS) if enabled else set())


@pytest.mark.parametrize("group", GROUP_FLAGS)
def test_disabled_group_is_not_scheduled_or_collected(group, db, source_env, monkeypatch):
    source_env.setenv(GROUP_FLAGS[group], "no")
    settings = get_settings()
    service = IngestionService(db, Mock(), settings)
    backend = BackendScheduler(db, service)
    monkeypatch.setattr(backend.scheduler, "start", lambda: None)
    backend.start()

    assert backend.scheduler.get_job(f"news-ingestion-{group}") is None
    assert all(backend.scheduler.get_job(f"news-ingestion-{other}") for other in GROUP_FLAGS if other != group)
    assert backend.scheduler.get_job("news-scoring") is not None

    flash = Mock(side_effect=AssertionError("disabled flash collection"))
    regular = Mock(side_effect=AssertionError("disabled regular task planning"))
    community = Mock(side_effect=AssertionError("disabled community collection"))
    monkeypatch.setattr(collectors._flash_pool, "start", flash)
    monkeypatch.setattr(collectors, "_regular_tasks", regular)
    monkeypatch.setattr(collectors._public_executor, "submit", community)
    assert service.collect(group)["skipped"] == 1
    assert collectors.collect_news(db.list_watchlist(), group=group, db=db) == ([], [])
    flash.assert_not_called()
    regular.assert_not_called()
    community.assert_not_called()


def test_disabled_source_names_and_ids_are_never_submitted(db, source_env, monkeypatch):
    source_env.setenv("DISABLED_NEWS_SOURCES", " cnBC  TOP NEWS , GOOGLE_NEWS , 财联社电报 ,  V2EX , ")
    watchlist = db.list_watchlist()
    enabled = collectors.configured_news_sources(watchlist, "fixture")
    assert {"CNBC Technology", "新浪全球快讯", "Hacker News 科技投资社区"} <= enabled
    assert {"CNBC Top News", "财联社电报", "V2EX 投资社区"}.isdisjoint(enabled)
    assert not any(name.startswith("Google News") for name in enabled)

    def submit_empty(*args, **kwargs):
        future = Future()
        future.set_result([])
        return future

    monkeypatch.setattr(collectors._executor, "submit", submit_empty)
    monkeypatch.setattr(collectors._public_executor, "submit", submit_empty)
    monkeypatch.setattr(collectors._flash_pool, "_fetch", lambda *_: [])
    attempts = Mock(wraps=db.begin_source_attempt)
    monkeypatch.setattr(db, "begin_source_attempt", attempts)
    assert set(collectors.collect_news(watchlist, "fixture", db=db)[1]) == enabled
    assert {call.args[0] for call in attempts.call_args_list} == enabled


@pytest.mark.parametrize("disable_yahoo", [False, True])
def test_disabled_quote_providers_are_not_called(disable_yahoo, db, source_env, monkeypatch):
    providers = " TENCENT , sina_QUOTES , EastMoney , FINNHUB_QUOTES "
    source_env.setenv("DISABLED_QUOTE_PROVIDERS", f"{providers}, Yahoo_quotes" if disable_yahoo else providers)
    source_env.setenv("FINNHUB_API_KEY", "fixture")
    settings = get_settings()
    app = create_app(settings, db=db, enable_background=False)
    quotes = app.state.quotes
    disabled = {name: Mock(return_value={}) for name in ("tencent", "sina", "eastmoney", "finnhub")}
    for name, fetch in disabled.items():
        monkeypatch.setattr(quotes, f"_{name}", fetch)
    yahoo = Mock(return_value=None)
    monkeypatch.setattr(quotes, "_yahoo", yahoo)
    attempts = Mock(wraps=db.begin_source_attempt)
    monkeypatch.setattr(db, "begin_source_attempt", attempts)
    instruments = [db.get_instrument("00700.HK"), db.get_instrument("NVDA.US")]
    try:
        assert quotes.refresh_quotes(instruments) == {}
    finally:
        quotes.close()
    for fetch in disabled.values():
        fetch.assert_not_called()
    assert yahoo.call_count == (0 if disable_yahoo else len(instruments))
    assert {call.args[0] for call in attempts.call_args_list} == (set() if disable_yahoo else {"yahoo_quotes"})


def test_source_settings_can_be_reloaded_after_env_changes(source_env):
    before = get_settings()
    source_env.setenv("ENABLE_COMMUNITY_FEEDS", "off")
    source_env.setenv("DISABLED_NEWS_SOURCES", "WSJ Markets")
    source_env.setenv("DISABLED_QUOTE_PROVIDERS", " SINA_quotes ")
    assert get_settings() is before

    get_settings.cache_clear()
    after = get_settings()
    assert after is not before
    assert not after.enable_community_feeds
    assert not after.news_source_enabled("WSJ Markets")
    assert not after.quote_provider_enabled("sina")
