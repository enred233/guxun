package com.yupan.stocknews.data

import kotlin.math.roundToInt
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
internal data class MarketMood(
    @SerialName("as_of") val asOf: String,
    val mood: String,
    val score: Int,
    val headline: String,
    val bullish: Int,
    val bearish: Int,
    val neutral: Int,
    val markets: List<MoodIndex>,
    val top: List<MoodNews>,
    @SerialName("hot_sectors") val hotSectors: List<String>,
)

@Serializable
internal data class MoodIndex(
    val market: Market,
    val label: String = "",
    @SerialName("change_pct") val changePct: Double? = null,
)

@Serializable
internal data class MoodNews(
    @SerialName("news_id") val newsId: String,
    val title: String,
    val signal: Signal,
    @SerialName("impact_score") val impactScore: Double,
)

@Serializable
data class SignalRecord(
    val samples: Int,
    @SerialName("hit_rate") val hitRate: Double?,
) {
    internal val hitPercent: Int?
        get() = hitRate?.takeIf { samples >= 20 && it in 0.0..1.0 }?.let { (it * 100).roundToInt() }

    internal fun description(): String? = when {
        samples < 0 -> null
        samples < 20 -> "样本还不够（${samples} 条），积累中"
        else -> hitPercent?.let { "次日命中 $it%（${samples} 次）" }
    }
}

@Serializable
internal data class SignalSummary(
    val samples: Int,
    @SerialName("hit_rate") val hitRate: Double?,
    @SerialName("avg_next_day_pct") val avgNextDayPct: Double?,
) {
    fun description(): String? = SignalRecord(samples, hitRate).description()
}

@Serializable
internal data class SignalStats(
    val overall: SignalSummary,
    @SerialName("by_market") val byMarket: Map<String, SignalSummary>,
    @SerialName("last_30d") val last30d: SignalSummary,
)
