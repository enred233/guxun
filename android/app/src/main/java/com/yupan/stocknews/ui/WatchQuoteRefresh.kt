package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.isQuoteMarketOpen
import com.yupan.stocknews.data.marketForInstrument
import com.yupan.stocknews.data.validPrice
import java.time.Instant

internal const val OPEN_QUOTE_INTERVAL_MS = 10_000L
internal const val CLOSED_QUOTE_INTERVAL_MS = 60_000L

internal fun WatchlistUiState.dueQuoteIds(
    ids: List<String>,
    lastAttempt: Map<String, Long>,
    elapsedMillis: Long,
    now: Instant,
): List<String> = ids.filter { id ->
    val last = lastAttempt[id] ?: return@filter true
    val market = marketForInstrument(id)
    val open = market != null && isQuoteMarketOpen(market, now, quotes[id]?.timing, markets.find { it.market == market })
    val interval = if (open) OPEN_QUOTE_INTERVAL_MS else CLOSED_QUOTE_INTERVAL_MS
    elapsedMillis - last >= interval
}

internal fun Quote?.afterQuoteRefresh(incoming: Quote?): Quote? =
    incoming?.takeIf { it.last.validPrice() != null } ?: this?.copy(stale = true)

internal fun WatchlistUiState.withQuoteBatch(
    ids: List<String>,
    requested: List<String>,
    items: List<Quote>,
    now: Instant,
): WatchlistUiState {
    val merged = quotes.toMutableMap()
    merged.keys.retainAll(ids.toSet())
    val incoming = items.associateBy(Quote::instrumentId)
    for (id in requested) {
        merged[id].afterQuoteRefresh(incoming[id])?.let { merged[id] = it }
    }
    return copy(quotes = merged).withQuoteAvailability(ids.size, now)
}

internal fun WatchlistUiState.withQuoteAvailability(size: Int, now: Instant): WatchlistUiState {
    val affected = quotes.values.count { quote ->
        val market = marketForInstrument(quote.instrumentId) ?: return@count false
        val session = markets.find { it.market == market }
        isQuoteMarketOpen(market, now, quote.timing, session) && quote.timing.possiblyStale(market, now, session)
    }
    val degraded = size > 0 && affected * 2 >= size
    return copy(quoteSourceDegraded = degraded, quoteWarningDismissed = degraded && quoteWarningDismissed)
}
