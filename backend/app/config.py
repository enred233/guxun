from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_DIR / ".env")


def _path(value: str, default: str) -> Path:
    path = Path(value or default)
    return path if path.is_absolute() else BACKEND_DIR / path


def _source_name(value: str) -> str:
    return " ".join(value.casefold().split())


def _env_source_names(name: str) -> frozenset[str]:
    return frozenset(_source_name(value) for value in os.getenv(name, "").split(",") if value.strip())


def _env_enabled(name: str, default: bool = True) -> bool:
    value = os.getenv(name, "").strip().casefold()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


@dataclass(frozen=True)
class CustomFeed:
    name: str
    url: str

    @property
    def source_id(self) -> str:
        digest = hashlib.sha256(self.url.encode()).hexdigest()[:16]
        return f"custom_rss:{digest}"


def _custom_feeds(value: str) -> tuple[CustomFeed, ...]:
    value = value.strip()
    if not value:
        return ()
    logger = logging.getLogger(__name__)
    if value.startswith("["):
        try:
            entries = json.loads(value)
        except (ValueError, RecursionError):
            logger.warning("Ignoring malformed CUSTOM_RSS_FEEDS JSON")
            return ()
    else:
        entries = [dict(zip(("name", "url"), entry.split("|", 1))) for entry in value.split(",")]

    feeds: dict[str, CustomFeed] = {}
    for index, entry in enumerate(entries, 1):
        try:
            name, raw = entry["name"].strip(), entry["url"].strip()
            if not name or not name.isprintable() or re.search(r"[\s\\\x00-\x1f\x7f]", raw):
                raise ValueError
            parts = urlsplit(raw)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
                raise ValueError
            if parts.port == 0:
                raise ValueError
            url = httpx.URL(raw)
            if not re.fullmatch(r"[a-zA-Z0-9.:-]+", url.raw_host.decode()):
                raise ValueError
            normalized = str(url.copy_with(fragment=None)) if parts.path else str(url.copy_with(path="/", fragment=None))
            feeds.setdefault(normalized, CustomFeed(name, normalized))
        except (AttributeError, KeyError, TypeError, ValueError, httpx.InvalidURL):
            logger.warning("Ignoring invalid CUSTOM_RSS_FEEDS entry %d", index)
    return tuple(feeds.values())


@dataclass(frozen=True)
class Settings:
    db_path: Path
    api_token: str
    scorer: str
    ingest_interval_sec: int
    finnhub_api_key: str
    public_url_file: Path
    cors_origins: tuple[str, ...] = ()
    scorer_cooldown_minutes: int = 60
    rescore_llm_interval_sec: int = 300
    fast_ingest_interval_sec: int = 60
    rumor_verdict_alerts: bool = field(default_factory=lambda: os.getenv("RUMOR_VERDICT_ALERTS", "0").strip() == "1")
    disabled_news_sources: frozenset[str] = frozenset()
    enable_cn_flash_feeds: bool = True
    enable_global_rss_feeds: bool = True
    enable_community_feeds: bool = True
    disabled_quote_providers: frozenset[str] = frozenset()

    custom_rss_feeds: tuple[CustomFeed, ...] = ()

    @property
    def enabled_custom_feeds(self) -> tuple[CustomFeed, ...]:
        return tuple(feed for feed in self.custom_rss_feeds if self.news_source_enabled(feed.source_id, feed.name))

    @property
    def ingest_intervals(self) -> dict[str, int]:
        return {"fast": max(30, self.fast_ingest_interval_sec), "regular": self.ingest_interval_sec,
                "community": max(300, self.ingest_interval_sec)}

    @property
    def enabled_ingest_intervals(self) -> dict[str, int]:
        enabled = {"fast": self.enable_cn_flash_feeds, "regular": self.enable_global_rss_feeds,
                   "community": self.enable_community_feeds}
        intervals = {group: seconds for group, seconds in self.ingest_intervals.items() if enabled[group]}
        if self.enabled_custom_feeds:
            intervals["custom"] = self.ingest_interval_sec
        return intervals

    def news_source_enabled(self, *names: str) -> bool:
        return self.disabled_news_sources.isdisjoint(_source_name(name) for name in names)

    def quote_provider_enabled(self, name: str) -> bool:
        provider = _source_name(name).removesuffix("_quotes")
        return self.disabled_quote_providers.isdisjoint((provider, f"{provider}_quotes"))


@lru_cache
def get_settings() -> Settings:
    scorer = os.getenv("SCORER", "openai").lower()
    if scorer not in {"openai", "kimi", "codex", "heuristic"}:
        scorer = "heuristic"
    return Settings(
        db_path=_path(os.getenv("DB_PATH", ""), "data/app.db"),
        api_token=os.getenv("API_TOKEN", ""),
        scorer=scorer,
        ingest_interval_sec=max(30, int(os.getenv("INGEST_INTERVAL_SEC", "180"))),
        fast_ingest_interval_sec=max(30, int(os.getenv("FAST_INGEST_INTERVAL_SEC", "60"))),
        finnhub_api_key=os.getenv("FINNHUB_API_KEY", ""),
        public_url_file=_path(os.getenv("PUBLIC_URL_FILE", ""), "data/public_url.txt"),
        cors_origins=tuple(
            origin.strip() for origin in os.getenv("CORS_ORIGINS", "").split(",") if origin.strip()
        ),
        scorer_cooldown_minutes=max(1, int(os.getenv("SCORER_COOLDOWN_MINUTES", "60"))),
        rescore_llm_interval_sec=max(30, int(os.getenv("RESCORE_LLM_INTERVAL_SEC", "300"))),
        custom_rss_feeds=_custom_feeds(os.getenv("CUSTOM_RSS_FEEDS", "")),
        disabled_news_sources=_env_source_names("DISABLED_NEWS_SOURCES"),
        enable_cn_flash_feeds=_env_enabled("ENABLE_CN_FLASH_FEEDS"),
        enable_global_rss_feeds=_env_enabled("ENABLE_GLOBAL_RSS_FEEDS"),
        enable_community_feeds=_env_enabled("ENABLE_COMMUNITY_FEEDS"),
        disabled_quote_providers=_env_source_names("DISABLED_QUOTE_PROVIDERS"),
    )
