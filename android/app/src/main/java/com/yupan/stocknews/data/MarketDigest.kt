package com.yupan.stocknews.data

import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.HttpException

internal enum class DigestKind(val wire: String, val label: String, val time: LocalTime) {
    MORNING("morning", "早报", LocalTime.of(8, 45)),
    CLOSE("close", "收盘小结", LocalTime.of(15, 10));

    companion object {
        fun fromWire(value: String?) = entries.find { it.wire == value }
    }
}

@Serializable
internal data class MarketDigest(
    val kind: String = "",
    @SerialName("as_of") val asOf: String = "",
    val headline: String = "",
    val markets: List<MoodIndex> = emptyList(),
    val items: List<DigestItem> = emptyList(),
) {
    fun notificationText() = (listOf(headline) + items.take(3).map { item ->
        item.rumorLabel?.let { "$it · ${item.title}" } ?: item.title
    }).joinToString("\n")
}

@Serializable
internal data class DigestItem(
    @SerialName("news_id") val newsId: String = "",
    val title: String = "",
    val signal: String? = null,
    @SerialName("impact_score") val impactScore: Double? = null,
    @SerialName("is_rumor") val isRumor: Boolean = false,
    @SerialName("rumor_status") val rumorStatus: String? = null,
) {
    val rumorLabel get() = RumorResolution.fromStatus(rumorStatus)?.label ?: "传闻".takeIf { isRumor || rumorStatus == "unverified" }
}

internal suspend fun StockApi.fetchTradingDigest(kind: DigestKind, now: Instant): MarketDigest? {
    val zone = ZoneId.of(Market.A.timezone)
    val date = now.atZone(zone).toLocalDate()
    if (!MarketSchedule.isWeekday(date)) return null
    try {
        val session = marketStatus().markets.find { it.market == Market.A }
        if (!MarketSchedule.isTradingDay(Market.A, now, session)) return null
        val report = digest(kind.wire, Market.A)
        if (report.kind != kind.wire || report.headline.isBlank() ||
            instantOrNull(report.asOf)?.atZone(zone)?.toLocalDate() != date
        ) return null
        return report.copy(items = report.items.filter { it.newsId.isNotBlank() && it.title.isNotBlank() }.distinctBy { it.newsId }.take(5))
    } catch (error: HttpException) {
        if (error.code() != 404) throw error
        error.response()?.errorBody()?.close()
        return null
    }
}
