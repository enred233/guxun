package com.yupan.stocknews.data

import java.time.Instant
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive

@Serializable
enum class Market(val label: String, val badge: String, internal val timezone: String, internal val quoteDelaySeconds: Int) {
    A("A股", "A", "Asia/Shanghai", 5),
    HK("港股", "港", "Asia/Hong_Kong", 900),
    US("美股", "美", "America/New_York", 15),
}

@Serializable
enum class Currency { CNY, HKD, USD }

@Serializable
enum class Signal(val label: String) {
    @SerialName("利好") POSITIVE("利好"),
    @SerialName("利空") NEGATIVE("利空"),
    @SerialName("观望") NEUTRAL("观望"),
}

@Serializable
enum class VerificationStatus {
    @SerialName("official") OFFICIAL,
    @SerialName("news") NEWS,
    @SerialName("unverified") UNVERIFIED,
}

enum class RumorResolution(val label: String) {
    CONFIRMED("传闻已证实"), DENIED("已辟谣");

    companion object {
        fun fromStatus(status: String?): RumorResolution? = when (status) {
            "confirmed" -> CONFIRMED
            "denied" -> DENIED
            else -> null
        }
    }
}

@Serializable
enum class SessionStatus(val label: String) {
    @SerialName("open") OPEN("开盘"),
    @SerialName("closed") CLOSED("休市"),
    @SerialName("pre") PRE("盘前"),
    @SerialName("post") POST("盘后"),
    @SerialName("holiday") HOLIDAY("假日休市"),
}

@Serializable
data class HealthResponse(val status: String, val time: String? = null)

@Serializable
data class MarketSession(
    val market: Market,
    val status: SessionStatus,
    val timezone: String,
    @SerialName("as_of") val asOf: String? = null,
    @Transient val estimated: Boolean = false,
)

@Serializable
data class MarketStatusResponse(val markets: List<MarketSession>)

@Serializable
data class MarketOverviewResponse(val indices: List<Quote>, val markets: List<MarketSession>)

internal data class MarketSnapshot(val markets: List<MarketSession>, val indexQuotes: Map<Market, Quote>)

@Serializable
data class Instrument(
    val id: String,
    val market: Market,
    val exchange: String,
    val symbol: String,
    val currency: Currency,
    @SerialName("tradable_for_mainland") val tradableForMainland: Boolean,
    @SerialName("name_zh") val nameZh: String? = null,
    @SerialName("name_en") val nameEn: String? = null,
    @SerialName("hk_stock_connect") val hkStockConnect: Boolean? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("cn_access") val cnAccess: CnAccess? = null,
) {
    val displayName: String
        get() = nameZh?.takeIf(String::isNotBlank) ?: nameEn?.takeIf(String::isNotBlank) ?: symbol
}

@Serializable
data class InstrumentListResponse(
    val items: List<Instrument>,
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
data class AddWatchlistItemRequest(@SerialName("instrument_id") val instrumentId: String)

@Serializable
data class WatchlistItem(
    @SerialName("instrument_id") val instrumentId: String,
    @SerialName("added_at") val addedAt: String,
    val instrument: Instrument,
)

@Serializable
data class WatchlistResponse(val items: List<WatchlistItem>)

@Serializable
data class Quote(
    @SerialName("instrument_id") val instrumentId: String,
    val currency: Currency,
    @SerialName("as_of") val asOf: String,
    @SerialName("delay_seconds") val delaySeconds: Int,
    val last: Double? = null,
    val change: Double? = null,
    @SerialName("change_pct") val changePct: Double? = null,
    val volume: Double? = null,
    val turnover: Double? = null,
    @SerialName("prev_close") val prevClose: Double? = null,
    @SerialName("market_status") val marketStatus: SessionStatus? = null,
    val open: Double? = null,
    val high: Double? = null,
    val low: Double? = null,
    val stale: Boolean = false,
    @Transient internal val receivedAtMillis: Long = System.currentTimeMillis(),
) {
    @Transient internal val timing = QuoteTiming(asOf, stale, marketStatus, receivedAtMillis, delaySeconds)
    internal val sessionStats: QuoteSessionStats
        get() = QuoteSessionStats(open.validPrice(), high.validPrice(), low.validPrice())
}

@Serializable
internal data class QuoteTiming(
    val asOf: String,
    val stale: Boolean,
    val marketStatus: SessionStatus?,
    val receivedAtMillis: Long,
    val delaySeconds: Int = 0,
) {
    fun possiblyStale(market: Market?, now: Instant, session: MarketSession? = null): Boolean {
        if (stale) return true
        val timestamp = instantOrNull(asOf) ?: return false
        if (market == null) return false
        val window = 15L * 60 + delaySeconds.coerceIn(0, market.quoteDelaySeconds)
        if (timestamp >= now.minusSeconds(window) || !isQuoteMarketOpen(market, now, this, session)) return false
        val cutoff = MarketSchedule.quoteCutoff(market, now, window, this, session) ?: return false
        return timestamp < cutoff
    }
}

internal fun Double?.validPrice(): Double? = this?.takeIf { it.isFinite() && it > 0.0 }

@Serializable
data class QuoteListResponse(
    val items: List<Quote>,
    @SerialName("as_of") val asOf: String,
)

@Serializable
data class NewsInstrumentRef(
    @SerialName("instrument_id") val instrumentId: String,
    val relevance: Double? = null,
    @SerialName("name_zh") val nameZh: String? = null,
    val market: Market? = null,
    @SerialName("change_pct") val changePct: Double? = null,
    @SerialName("signal") private val wireSignal: JsonElement? = null,
) {
    val signal: Signal?
        get() = (wireSignal as? JsonPrimitive)?.takeIf { it.isString }?.content?.let { value ->
            Signal.entries.firstOrNull { it.label == value.trim() }
        }
}

@Serializable
data class CnAccess(
    val route: String = "",
    val note: String = "",
    val proxies: List<CnProxy> = emptyList(),
) {
    internal val showInDetails: Boolean
        get() = note.isNotBlank() && when (route) {
            // The wire format uses A for both the main board and boards with entry requirements.
            "A" -> listOf("创业板", "科创板", "北交所", "北京证券交易所", "10万", "50万").any(note::contains)
            "HK_CONNECT", "QDII", "NONE" -> true
            else -> false
        }
}

@Serializable
data class CnProxy(
    @SerialName("instrument_id") val instrumentId: String = "",
    val symbol: String = "",
    @SerialName("name_zh") val nameZh: String = "",
    val why: String = "",
)

@Serializable
data class RelatedSource(
    @SerialName("source_name") val sourceName: String,
    @SerialName("published_at") val publishedAt: String,
    @SerialName("source_url") val sourceUrl: String? = null,
    @SerialName("source_type") val sourceType: String? = null,
)

@Serializable
data class NewsItem(
    val id: String,
    val title: String,
    @SerialName("source_name") val sourceName: String,
    @SerialName("published_at") val publishedAt: String,
    @SerialName("is_rumor") val isRumor: Boolean,
    @SerialName("verification_status") val verificationStatus: VerificationStatus,
    @SerialName("impact_score") val impactScore: Double,
    val signal: Signal,
    val reason: String,
    val instruments: List<NewsInstrumentRef>,
    val summary: String? = null,
    @SerialName("source_url") val sourceUrl: String? = null,
    val author: String? = null,
    val credibility: Int? = null,
    @SerialName("model_version") val modelVersion: String? = null,
    @SerialName("title_original") val titleOriginal: String? = null,
    val analysis: String? = null,
    @SerialName("event_type") val eventType: String? = null,
    val lang: String? = null,
    @SerialName("score_breakdown") val scoreBreakdown: ScoreBreakdown? = null,
    @SerialName("related_sources") val relatedSources: List<RelatedSource> = emptyList(),
    @SerialName("scored_at") val scoredAt: String? = null,
    @SerialName("source_type") private val wireSourceType: JsonElement? = null,
    @SerialName("source_display") private val wireSourceDisplay: JsonElement? = null,
    @SerialName("track_record") private val wireTrackRecord: JsonElement? = null,
    @SerialName("cn_access") val cnAccess: CnAccess? = null,
    @SerialName("rumor_status") val rumorStatus: String? = null,
    @SerialName("rumor_status_at") val rumorStatusAt: String? = null,
    @SerialName("alert_reason") val alertReason: String? = null,
) {
    @Transient
    val trackRecord: SignalRecord? = wireTrackRecord?.let {
        try {
            wireJson.decodeFromJsonElement<SignalRecord>(it)
        } catch (_: SerializationException) {
            null
        }
    }

    private val flaggedUnverified: Boolean get() = isRumor || verificationStatus == VerificationStatus.UNVERIFIED

    internal val sourceType: String? get() = (wireSourceType as? JsonPrimitive)?.content?.trim()?.lowercase()

    internal val isCommunity: Boolean
        get() = when (sourceType) {
            "community", "social" -> true
            "news", "official", "media", "custom_rss", "legacy_rss" -> false
            else -> flaggedUnverified && sourceName.trimStart().startsWith("Reddit r/", ignoreCase = true)
        }

    internal val sourceDisplay: String?
        get() = (wireSourceDisplay as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()
            ?.takeIf(String::isNotBlank)

    val resolution get() = RumorResolution.fromStatus(rumorStatus)
    val unverified: Boolean get() = resolution == null && (rumorStatus == "unverified" || flaggedUnverified || isCommunity)
}

@Serializable
data class NewsListResponse(
    val items: List<NewsItem>,
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
data class ScoreBreakdown(
    @SerialName("sentiment_strength") val sentimentStrength: Double? = null,
    val novelty: Double? = null,
    @SerialName("source_cred") val sourceCred: Double? = null,
    val reaction: Double? = null,
    val recency: Double? = null,
)

@Serializable
data class QuoteSparkline(
    @SerialName("instrument_id") val instrumentId: String,
    val points: List<Double>,
    @SerialName("prev_close") val prevClose: Double? = null,
    @SerialName("as_of") val asOf: String? = null,
)

@Serializable
internal data class SparklineResponse(val items: List<QuoteSparkline>)

@Serializable
data class PricePoint(val t: String, val p: Double, val v: Double? = null)

@Serializable
data class PriceHistory(
    @SerialName("instrument_id") val instrumentId: String,
    val range: String,
    val points: List<PricePoint>,
    @SerialName("prev_close") val prevClose: Double? = null,
    val currency: Currency? = null,
)

@Serializable
data class ServerInfo(
    val version: String? = null,
    @SerialName("public_url") val publicUrl: String? = null,
    @SerialName("lan_urls") val lanUrls: List<String> = emptyList(),
    val scorer: String? = null,
    @SerialName("last_ingest_at") val lastIngestAt: String? = null,
    @SerialName("news_count_24h") val newsCount24h: Int? = null,
    @SerialName("ingest_intervals") val ingestIntervals: Map<String, Int>? = null,
    @SerialName("scorer_counts_6h") val scorerCounts6h: Map<String, Int>? = null,
    val sources: Map<String, SourceHealth>? = null,
)

enum class ThemeMode(val label: String) {
    SYSTEM("跟随系统"),
    LIGHT("浅色"),
    DARK("深色"),
}

data class AppSettings(
    val serverUrl: String = "",
    val credential: ServerCredential? = null,
    val demoMode: Boolean = false,
    val redUp: Boolean = true,
    val theme: ThemeMode = ThemeMode.SYSTEM,
    val dynamicColor: Boolean = true,
    val manualServerUrl: String = "",
    internal val serverConfigRevision: Long = 0,
)

enum class DataSource { LIVE, DEMO, CACHE, TENCENT }

internal data class NewsArticle(val item: NewsItem, val fromCache: Boolean = false)

data class NewsFeed(
    val items: List<NewsItem>,
    val updatedAt: Instant,
    val source: DataSource,
    val nextCursor: String? = null,
    val excludedIds: Set<String> = emptySet(),
)

data class QuoteSessionStats(
    val open: Double?,
    val high: Double?,
    val low: Double?,
)

data class QuoteSnapshot(
    val items: List<Quote>,
    val asOf: String,
    val source: DataSource,
    val stats: Map<String, QuoteSessionStats> = emptyMap(),
)

data class ConnectionResult(val latencyMs: Long, val serverInfo: ServerInfo)

class DataUnavailableException(message: String, cause: Throwable? = null) : Exception(message, cause)
