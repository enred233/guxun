package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.SessionStatus
import com.yupan.stocknews.ui.market.QuoteFreshness
import com.yupan.stocknews.ui.market.freshness
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WatchQuoteRefreshTest {
    private val now = Instant.parse("2026-11-25T03:45:00Z")
    private val a = quote("600519.SH", Currency.CNY, SessionStatus.CLOSED)
    private val hk = quote("00700.HK", Currency.HKD, SessionStatus.OPEN)
    private val us = quote("AAPL.US", Currency.USD, SessionStatus.CLOSED)
    private val ids = listOf(a.instrumentId, hk.instrumentId, us.instrumentId)

    private fun quote(id: String, currency: Currency, status: SessionStatus) =
        Quote(id, currency, now.toString(), 0, last = 42.0, marketStatus = status, receivedAtMillis = now.toEpochMilli())

    @Test
    fun mixedListOnlyRequestsMarketsThatAreDue() {
        val state = WatchlistUiState().withQuoteBatch(ids, ids, listOf(a, hk, us), now)
        val attempted = ids.associateWith { 100L }
        assertEquals(ids, state.dueQuoteIds(ids, emptyMap(), 100L, now))
        assertTrue(state.dueQuoteIds(ids, attempted, 10_099L, now).isEmpty())
        assertEquals(listOf(hk.instrumentId), state.dueQuoteIds(ids, attempted, 10_100L, now))
        assertEquals(listOf(hk.instrumentId), state.dueQuoteIds(ids, attempted, 60_099L, now))
        assertEquals(ids, state.dueQuoteIds(ids, attempted, 60_100L, now))

        val night = Instant.parse("2026-11-25T19:00:00Z")
        assertEquals(listOf(us.instrumentId), state.dueQuoteIds(ids, attempted, 10_100L, night))
    }

    @Test
    fun officialHolidayOverridesOpeningHoursWhenQuoteHasNoStatus() {
        val hkId = listOf(hk.instrumentId)
        val holiday = MarketSession(Market.HK, SessionStatus.HOLIDAY, Market.HK.timezone, now.toString())
        val state = WatchlistUiState(markets = listOf(holiday))
        assertTrue(state.dueQuoteIds(hkId, hkId.associateWith { 0L }, 10_000L, now).isEmpty())
        assertEquals(hkId, state.dueQuoteIds(hkId, hkId.associateWith { 0L }, 60_000L, now))
    }

    @Test fun firstQuoteAfterLunchDoesNotTriggerAnOutageOrFadeThePrice() {
        val resumed = Instant.parse("2026-11-25T05:01:00Z")
        val lastTrade = a.copy(asOf = "2026-11-25T03:29:00Z", receivedAtMillis = resumed.toEpochMilli(),
            marketStatus = SessionStatus.OPEN, delaySeconds = 5)
        val selected = listOf(a.instrumentId)
        val state = WatchlistUiState().withQuoteBatch(selected, selected, listOf(lastTrade), resumed)
        assertFalse(state.quoteSourceDegraded)
        assertFalse(lastTrade.timing.possiblyStale(Market.A, resumed))
        val afterClose = Instant.parse("2026-11-25T08:00:00Z")
        val close = lastTrade.copy(asOf = "2026-11-25T07:00:00Z", marketStatus = SessionStatus.CLOSED,
            receivedAtMillis = afterClose.toEpochMilli())
        assertEquals(QuoteFreshness.CLOSED, close.timing.freshness(Market.A, afterClose))
    }

    @Test
    fun halfOfAllSelectedStocksTriggersOnlyDuringTheirOwnSession() {
        val pair = listOf(a.instrumentId, hk.instrumentId)
        val staleOpen = hk.copy(stale = true)
        val state = WatchlistUiState()
        assertFalse(state.withQuoteBatch(emptyList(), emptyList(), emptyList(), now).quoteSourceDegraded)
        assertFalse(state.withQuoteBatch(pair, pair, listOf(a.copy(stale = true), hk), now).quoteSourceDegraded)
        assertTrue(state.withQuoteBatch(pair, pair, listOf(a, staleOpen), now).quoteSourceDegraded)
        // An omitted row without any previous price is still in the denominator.
        assertFalse(state.withQuoteBatch(ids, ids, listOf(a, staleOpen), now).quoteSourceDegraded)
        val openA = a.copy(marketStatus = SessionStatus.OPEN, stale = true)
        assertTrue(state.withQuoteBatch(ids, ids, listOf(openA, staleOpen, us), now).quoteSourceDegraded)
    }

    @Test
    fun dismissalLastsThroughAnOutageAndResetsOnRecovery() {
        val pair = listOf(a.instrumentId, hk.instrumentId)
        val bad = listOf(a, hk.copy(stale = true))
        val degraded = WatchlistUiState().withQuoteBatch(pair, pair, bad, now)
        val dismissed = degraded.copy(quoteWarningDismissed = true).withQuoteBatch(pair, pair, bad, now)
        assertTrue(dismissed.quoteWarningDismissed)
        val restored = dismissed.withQuoteBatch(pair, listOf(hk.instrumentId), listOf(hk), now)
        assertFalse(restored.quoteSourceDegraded)
        assertFalse(restored.quoteWarningDismissed)
        val nextOutage = restored.withQuoteBatch(pair, pair, bad, now)
        assertTrue(nextOutage.quoteSourceDegraded)
        assertFalse(nextOutage.quoteWarningDismissed)
    }

    @Test
    fun partialAndRepeatedFailuresKeepLastPriceAndSourceTime() {
        val state = WatchlistUiState().withQuoteBatch(ids, ids, listOf(a, hk, us), now)
        val next = hk.copy(last = 43.5, asOf = now.plusSeconds(10).toString())
        val partial = state.withQuoteBatch(ids, ids, listOf(a.copy(last = null), next), now.plusSeconds(10))
        assertEquals(a.copy(stale = true), partial.quotes[a.instrumentId])
        assertEquals(us.copy(stale = true), partial.quotes[us.instrumentId])
        val requested = listOf(hk.instrumentId)
        val failed = partial.withQuoteBatch(ids, requested, emptyList(), now.plusSeconds(20))
            .withQuoteBatch(ids, requested, emptyList(), now.plusSeconds(30))
        assertEquals(next.copy(stale = true), failed.quotes[hk.instrumentId])
        assertEquals(a.copy(stale = true), failed.quotes[a.instrumentId])
        val removed = failed.withQuoteBatch(requested, requested, listOf(next), now.plusSeconds(40))
        assertEquals(mapOf(hk.instrumentId to next), removed.quotes)
    }
}
