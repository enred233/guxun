from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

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

    @property
    def ingest_intervals(self) -> dict[str, int]:
        return {"fast": max(30, self.fast_ingest_interval_sec), "regular": self.ingest_interval_sec,
                "community": max(300, self.ingest_interval_sec)}

    @property
    def enabled_ingest_intervals(self) -> dict[str, int]:
        enabled = {"fast": self.enable_cn_flash_feeds, "regular": self.enable_global_rss_feeds,
                   "community": self.enable_community_feeds}
        return {group: seconds for group, seconds in self.ingest_intervals.items() if enabled[group]}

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
        disabled_news_sources=_env_source_names("DISABLED_NEWS_SOURCES"),
        enable_cn_flash_feeds=_env_enabled("ENABLE_CN_FLASH_FEEDS"),
        enable_global_rss_feeds=_env_enabled("ENABLE_GLOBAL_RSS_FEEDS"),
        enable_community_feeds=_env_enabled("ENABLE_COMMUNITY_FEEDS"),
        disabled_quote_providers=_env_source_names("DISABLED_QUOTE_PROVIDERS"),
    )
