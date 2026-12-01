package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSchedule
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.QuoteSparkline
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlin.time.Duration.Companion.minutes

internal data class CachedSparkline(
    val line: QuoteSparkline? = null,
    val lastSuccessMs: Long? = null,
    val retryAtMs: Long? = null,
) {
    fun isDue(nowMs: Long): Boolean {
        val next = retryAtMs ?: lastSuccessMs?.plus(5.minutes.inWholeMilliseconds) ?: return true
        return nowMs >= next
    }

    fun refreshed(incoming: QuoteSparkline?, failed: Boolean, nowMs: Long): CachedSparkline = when {
        incoming != null -> CachedSparkline(incoming, lastSuccessMs = nowMs)
        else -> copy(line = line.takeIf { failed }, retryAtMs = nowMs + 1.minutes.inWholeMilliseconds)
    }
}

internal data class DatedSparkline(val line: QuoteSparkline, val previousDate: LocalDate?)

internal fun QuoteSparkline.forDisplay(market: Market, now: Instant, session: MarketSession?): DatedSparkline? {
    val time = asOf?.let(::parseTimestamp)?.takeUnless { it > now } ?: return null
    val date = time.atZone(ZoneId.of(market.timezone)).toLocalDate()
    val latest = MarketSchedule.latestOpenedDate(market, now, session)
    return DatedSparkline(this, date.takeUnless { it == latest })
}
