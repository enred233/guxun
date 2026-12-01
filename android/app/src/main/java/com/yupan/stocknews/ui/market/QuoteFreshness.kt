package com.yupan.stocknews.ui.market

import androidx.compose.runtime.compositionLocalOf
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.QuoteTiming
import com.yupan.stocknews.data.isQuoteMarketOpen
import com.yupan.stocknews.data.marketForInstrument
import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.parseTimestamp
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.flow

internal val LocalQuoteNow = compositionLocalOf { Instant.now() }
internal val quoteClock = flow {
    while (true) {
        emit(Instant.now())
        delay(30_000)
    }
}

internal fun QuoteTiming.staleLabel(market: Market?, now: Instant, session: MarketSession? = null): String? {
    if (!possiblyStale(market, now, session)) return null
    val clock = parseTimestamp(asOf)?.let(::formatLocalClock)
    return if (clock == null) "可能过期" else "可能过期 · $clock"
}

internal data class QuoteTimeLine(val text: String, val stale: Boolean = false)

internal enum class QuoteFreshness(val label: String) {
    REALTIME("实时"), DELAYED("延迟"), CLOSED("已收盘"), STALE("可能过期"),
}

internal fun QuoteTiming?.freshness(market: Market?, now: Instant, session: MarketSession? = null): QuoteFreshness =
    when {
        this == null || parseTimestamp(asOf) == null || possiblyStale(market, now, session) -> QuoteFreshness.STALE
        market != null && !isQuoteMarketOpen(market, now, this, session) -> QuoteFreshness.CLOSED
        delaySeconds >= 60 -> QuoteFreshness.DELAYED
        else -> QuoteFreshness.REALTIME
    }

private val secondsClock = DateTimeFormatter.ofPattern("HH:mm:ss", Locale.ROOT)
private val minutesClock = DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT)
private val tradingDate = DateTimeFormatter.ofPattern("MM-dd", Locale.ROOT)

internal fun Quote?.timeLine(
    now: Instant,
    session: MarketSession? = null,
    displayZone: ZoneId = ZoneId.systemDefault(),
): QuoteTimeLine {
    if (this == null) return QuoteTimeLine("行情暂无")
    val market = marketForInstrument(instrumentId)
    val status = timing.freshness(market, now, session)
    val local = parseTimestamp(asOf)?.atZone(displayZone) ?: return QuoteTimeLine("${status.label} · —", stale = true)
    return when (status) {
        QuoteFreshness.STALE -> QuoteTimeLine("${status.label} · ${minutesClock.format(local)}", stale = true)
        QuoteFreshness.CLOSED -> {
            val exchangeDate = local.withZoneSameInstant(ZoneId.of(requireNotNull(market).timezone))
            QuoteTimeLine("${status.label} · ${tradingDate.format(exchangeDate)}")
        }
        QuoteFreshness.DELAYED -> QuoteTimeLine("${status.label}${delaySeconds / 60}分 · ${minutesClock.format(local)}")
        QuoteFreshness.REALTIME -> QuoteTimeLine("${status.label} · ${secondsClock.format(local)}")
    }
}
