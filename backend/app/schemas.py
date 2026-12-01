from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

Market = Literal["A", "HK", "US"]
Signal = Literal["利好", "利空", "观望"]
VerificationStatus = Literal["official", "news", "unverified"]
RumorStatus = Literal["unverified", "confirmed", "denied"]


class Instrument(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    market: Market
    exchange: str
    symbol: str
    name_zh: str | None = None
    name_en: str | None = None
    currency: Literal["CNY", "HKD", "USD"]
    instrument_type: Literal["equity", "etf", "index"] | None = None
    tradable_for_mainland: bool
    hk_stock_connect: bool | None = None
    updated_at: str


class CnProxy(BaseModel):
    instrument_id: str
    symbol: str
    name_zh: str
    why: str = Field(max_length=12)


class CnAccess(BaseModel):
    route: Literal["A", "HK_CONNECT", "QDII", "NONE"]
    note: str = Field(max_length=20)
    proxies: list[CnProxy] = Field(default_factory=list, max_length=2)


class InstrumentDetail(Instrument):
    cn_access: CnAccess | None = None


class InstrumentListResponse(BaseModel):
    items: list[Instrument]
    next_cursor: str | None = None


class AddWatchlistItemRequest(BaseModel):
    instrument_id: str = Field(min_length=1, max_length=32)


class WatchlistItem(BaseModel):
    instrument_id: str
    added_at: str
    instrument: Instrument


class WatchlistResponse(BaseModel):
    items: list[WatchlistItem]


class WatchlistImportRequest(BaseModel):
    items: list[JsonValue] = Field(max_length=200, description="Each entry should contain a string instrument_id.")

    def instrument_ids(self) -> list[str | None]:
        ids = [item.get("instrument_id") if isinstance(item, dict) else None for item in self.items]
        return [value if isinstance(value, str) and value.strip() else None for value in ids]


class InvalidWatchlistEntry(BaseModel):
    position: int = Field(ge=0, description="Zero-based index in the submitted items.")
    instrument_id: str | None
    error: Literal["invalid_id", "not_found", "not_stock_connect", "not_tradable"]


class WatchlistImportResponse(WatchlistResponse):
    added: int
    skipped: int
    invalid: list[InvalidWatchlistEntry]


class Quote(BaseModel):
    instrument_id: str
    last: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    change: float | None = None
    change_pct: float | None = None
    volume: float | None = None
    turnover: float | None = None
    prev_close: float | None = None
    currency: Literal["CNY", "HKD", "USD"]
    as_of: str
    delay_seconds: int = Field(ge=0)
    stale: bool = False
    market_status: Literal["open", "closed", "pre", "post", "holiday"] | None = None


class QuoteListResponse(BaseModel):
    items: list[Quote]
    as_of: str


class PricePoint(BaseModel):
    t: str
    p: float
    v: float | None = None


class Sparkline(BaseModel):
    instrument_id: str
    points: list[float] = Field(max_length=60)
    prev_close: float | None
    as_of: AwareDatetime | None


class SparklineListResponse(BaseModel):
    items: list[Sparkline] = Field(max_length=30)


class PriceHistory(BaseModel):
    instrument_id: str
    range: str
    prev_close: float | None = None
    currency: Literal["CNY", "HKD", "USD"]
    points: list[PricePoint]


class MarketSession(BaseModel):
    market: Market
    status: Literal["open", "closed", "pre", "post", "holiday"]
    timezone: str
    as_of: str | None = None


class MarketStatusResponse(BaseModel):
    markets: list[MarketSession]


class MarketOverviewResponse(BaseModel):
    indices: list[Quote]
    markets: list[MarketSession]
    as_of: str


class MoodIndex(BaseModel):
    market: Market
    change_pct: float | None
    label: str


class SignalSummary(BaseModel):
    samples: int = Field(ge=0)
    hit_rate: float | None = Field(ge=0, le=1)
    avg_next_day_pct: float | None


class SignalStats(BaseModel):
    overall: SignalSummary
    by_market: dict[Market, SignalSummary]
    last_30d: SignalSummary


class MoodNews(BaseModel):
    news_id: str
    title: str
    signal: Signal
    impact_score: float = Field(ge=0, le=100)


class DigestNews(MoodNews):
    is_rumor: bool
    rumor_status: RumorStatus | None


class Digest(BaseModel):
    kind: Literal["morning", "close"]
    as_of: str
    headline: str = Field(max_length=40)
    markets: list[MoodIndex]
    items: list[DigestNews] = Field(max_length=5)


class MarketMood(BaseModel):
    as_of: str
    mood: Literal["偏多", "偏空", "中性"]
    score: int = Field(ge=-100, le=100)
    bullish: int = Field(ge=0)
    bearish: int = Field(ge=0)
    neutral: int = Field(ge=0)
    headline: str = Field(max_length=30)
    markets: list[MoodIndex]
    top: list[MoodNews] = Field(max_length=3)
    hot_sectors: list[str] = Field(max_length=3)


class ScoreBreakdown(BaseModel):
    sentiment_strength: float | None = None
    novelty: float | None = None
    source_cred: float | None = None
    reaction: float | None = None
    recency: float | None = None


class NewsInstrumentRef(BaseModel):
    instrument_id: str
    relevance: float | None = Field(default=None, ge=0, le=1)
    name_zh: str | None = None
    market: Market | None = None
    change_pct: float | None = None


class RelatedSource(BaseModel):
    source_name: str
    source_type: str | None = None
    source_url: str | None = None
    published_at: str


class TrackRecord(BaseModel):
    samples: int = Field(ge=20)
    hit_rate: float = Field(ge=0, le=1)


class NewsItem(BaseModel):
    id: str
    title: str
    summary: str = ""
    source_name: str
    source_display: str | None = None
    source_type: str | None = None
    source_url: str | None = None
    related_sources: list[RelatedSource] = Field(default_factory=list)
    author: str | None = None
    published_at: str
    scored_at: str | None = None
    is_rumor: bool
    rumor_status: RumorStatus | None = None
    rumor_status_at: str | None = None
    alert_reason: Literal["new", "score_up", "rumor_confirmed", "rumor_denied"] | None = None
    verification_status: VerificationStatus
    credibility: int | None = Field(default=None, ge=0, le=100)
    impact_score: float = Field(ge=0, le=100)
    signal: Signal
    reason: str
    instruments: list[NewsInstrumentRef]
    cn_access: CnAccess | None = None
    track_record: TrackRecord | None = None
    model_version: str | None = None
    title_original: str | None = None
    analysis: str | None = None
    event_type: str | None = None
    lang: Literal["zh", "en"] = "zh"
    score_breakdown: ScoreBreakdown | None = None


class NewsListResponse(BaseModel):
    items: list[NewsItem]
    next_cursor: str | None = None


class SourceHealth(BaseModel):
    last_success_at: str | None = Field(json_schema_extra={"format": "date-time"})
    error_count: int = Field(ge=0)
    consecutive_failures: int = Field(ge=0)
    last_error: str | None
    cooldown_until: AwareDatetime | None
    status: Literal["ok", "degraded", "down", "cooling"]


class ServerInfo(BaseModel):
    version: str
    public_url: str | None = None
    lan_urls: list[str]
    scorer: str
    scorer_cooldown_seconds: int = Field(ge=0)
    rescore_queue_length: int = Field(ge=0)
    translation_queue_length: int = Field(ge=0)
    sources: dict[str, SourceHealth]
    ingest_intervals: dict[str, int]
    scorer_counts_6h: dict[str, int]
    last_ingest_at: str | None = None
    news_count_24h: int


class DiagnosticsScorer(BaseModel):
    preferred_provider: str
    active_provider: str
    model: str | None
    base_url_configured: bool
    api_key_configured: bool
    cooldown_remaining_seconds: int = Field(ge=0)
    monthly_usage_usd: float | None = Field(ge=0)
    monthly_budget_usd: float | None = Field(ge=0)


class DiagnosticsSourceHealth(BaseModel):
    last_success_at: str | None = Field(json_schema_extra={"format": "date-time"})
    error_count: int = Field(ge=0)
    consecutive_failures: int = Field(ge=0)
    cooldown_until: AwareDatetime | None
    status: Literal["ok", "degraded", "down", "cooling"]


class DiagnosticsCustomFeed(BaseModel):
    id: str
    name: str


class DiagnosticsSources(BaseModel):
    custom_rss_feeds: list[DiagnosticsCustomFeed]
    enabled_news_sources: list[str]
    enable_cn_flash_feeds: bool
    enable_global_rss_feeds: bool
    enable_community_feeds: bool
    disabled_news_sources: list[str]
    disabled_quote_providers: list[str]
    health: dict[str, DiagnosticsSourceHealth]


class DiagnosticsStorage(BaseModel):
    db_size_bytes: int = Field(ge=0)
    wal_size_bytes: int = Field(ge=0)
    shm_size_bytes: int = Field(ge=0)
    news_count: int = Field(ge=0)
    unscored_news_count: int = Field(ge=0)
    watchlist_count: int = Field(ge=0)


class Diagnostics(BaseModel):
    version: str
    uptime_seconds: int = Field(ge=0)
    scorer: DiagnosticsScorer
    sources: DiagnosticsSources
    storage: DiagnosticsStorage
    token_configured: bool


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    time: str | None = None


class Error(BaseModel):
    error: str
    message: str
