"""Shared data contract between backend and scoring. See docs/SCORING_INTERFACE.md.

Do NOT rename fields. Add new fields only as optional with defaults.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Optional

from .claims import ClaimAssessment

Market = Literal["A", "HK", "US"]
Signal = Literal["利好", "利空", "观望"]
Verification = Literal["official", "news", "unverified"]
SourceType = Literal["official", "media", "aggregator", "social", "custom_rss", "legacy_rss"]
# Historical RSS with ambiguous attribution gets the same conservative trust as a custom feed.
UNVERIFIED_RSS_TYPES = ("custom_rss", "legacy_rss")
FLASH_SOURCES = frozenset({"新浪全球快讯", "东方财富全球快讯", "财联社电报"})


@dataclass
class RawNews:
    id: str
    title: str
    summary: str
    source_name: str
    published_at: datetime  # timezone-aware UTC
    source_type: SourceType = "media"
    lang: Literal["zh", "en"] = "zh"
    source_url: Optional[str] = None
    author: Optional[str] = None
    instrument_hints: list[str] = field(default_factory=list)  # ids the source already tagged, e.g. ["NVDA.US"]
    community_discussions: int = 0  # distinct matching posts within the cluster, capped at four
    rumor_resolution: Optional[Literal["confirmed", "denied", "unverified"]] = None
    # Unmerged issuer codes for a stored filing. Standalone inputs use their own hints.
    filing_issuer_ids: Optional[list[str]] = None
    corroborating_sources: int = 0  # additional independent publishers identified by the backend

    @property
    def filing_hints(self) -> list[str]:
        return self.instrument_hints if self.filing_issuer_ids is None else self.filing_issuer_ids


@dataclass
class InstrumentLite:
    id: str  # 600519.SH / 00700.HK / NVDA.US
    symbol: str
    market: Market
    name_zh: Optional[str] = None
    name_en: Optional[str] = None
    aliases: list[str] = field(default_factory=list)  # e.g. ["茅台", "英伟达", "Nvidia", "Jensen Huang"]


@dataclass
class QuoteMove:
    change_pct: Optional[float] = None   # % move since news published (or today's change if unknown)
    volume_ratio: Optional[float] = None  # volume vs typical, 1.0 = normal


@dataclass
class InstrumentRef:
    instrument_id: str
    relevance: float  # 0..1


@dataclass
class ScoreBreakdown:
    sentiment_strength: float  # 0..1
    novelty: float             # 0..1
    source_cred: float         # 0..1
    reaction: Optional[float]  # 0..1, None = unknown yet
    recency: float             # 0..1
    quote_only: bool = False   # observed market move without new fundamental facts
    direct_fundamental: bool = False  # material event involving a direct company
    low_information_qa: bool = False  # investor-platform reply with no substantive update


@dataclass
class ScoreResult:
    news_id: str
    title_zh: str
    signal: Signal
    reason: str                 # <= 40 Chinese chars, plain language, no buy/sell wording
    analysis: str               # 2-4 sentences Chinese: why, what to watch, uncertainty
    instruments: list[InstrumentRef]
    is_rumor: bool
    verification_status: Verification
    credibility: Optional[int]  # 0..100, required when is_rumor
    sentiment: float            # -1..1
    breakdown: ScoreBreakdown
    impact_score: float         # 0..100
    model_version: str          # e.g. "kimi-k3.1-pro/prompt-v1" or "heuristic-v1"
    event_type: Optional[str] = None  # earnings / m&a / policy / management / product / macro / rumor / other
    claim_assessment: Optional[ClaimAssessment] = None
