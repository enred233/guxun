package com.yupan.stocknews.data

import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.market.staleLabel
import com.yupan.stocknews.widgets.WidgetStock
import com.yupan.stocknews.widgets.widgetQuoteWarning
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class QuoteFreshnessTest {
    private val open = Instant.parse("2026-11-24T02:00:00Z")
    private val base = QuoteTiming(open.toString(), false, null, open.toEpochMilli())

    @Test
    fun decodesOldAndNewQuotesAndHonorsFlagEvenOutsideTradingHours() {
        val fields = """"instrument_id":"ABC.US","currency":"USD","as_of":"$open","delay_seconds":0"""
        val legacy = wireJson.decodeFromString<Quote>("{$fields}")
        val flagged = wireJson.decodeFromString<Quote>("{$fields,\"stale\":true,\"future\":1}")
        assertFalse(legacy.stale)
        assertNull(legacy.timing.staleLabel(Market.US, open))
        assertEquals("可能过期 · ${formatLocalClock(open)}", flagged.timing.staleLabel(Market.US, open))
        assertEquals("可能过期", flagged.timing.copy(asOf = "?").staleLabel(Market.US, open))
    }

    @Test
    fun appliesStrictFifteenMinuteBoundaryToQuoteTime() {
        assertNull(base.copy(asOf = open.minusSeconds(900).toString()).staleLabel(Market.A, open))
        val older = base.copy(asOf = open.minusSeconds(901).toString())
        assertEquals("可能过期 · ${formatLocalClock(open.minusSeconds(901))}", older.staleLabel(Market.A, open))
        assertNull(base.copy(asOf = open.plusSeconds(60).toString()).staleLabel(Market.A, open))
        assertNull(base.copy(asOf = "?").staleLabel(Market.A, open))
    }

    @Test
    fun knownFeedDelayExtendsTheBoundary() {
        val delayed = base.copy(delaySeconds = 900)
        val now = open.plusSeconds(1800)
        assertNull(delayed.copy(asOf = now.minusSeconds(1200).toString()).staleLabel(Market.HK, now))
        assertNull(delayed.copy(asOf = now.minusSeconds(1800).toString()).staleLabel(Market.HK, now))
        assertEquals(
            "可能过期 · ${formatLocalClock(now.minusSeconds(1801))}",
            delayed.copy(asOf = now.minusSeconds(1801).toString()).staleLabel(Market.HK, now),
        )
    }

    @Test fun lunchConsumesNoTradingTimeAndDelayGraceIsCappedPerMarket() {
        val now = Instant.parse("2026-11-24T05:01:00Z")
        val largeDelay = base.copy(delaySeconds = 3600)
        for ((market, cutoff) in listOf(Market.A to "2026-11-24T03:15:55Z", Market.HK to "2026-11-24T03:31:00Z")) {
            assertFalse(largeDelay.copy(asOf = cutoff).possiblyStale(market, now))
            assertTrue(largeDelay.copy(asOf = Instant.parse(cutoff).minusMillis(1).toString()).possiblyStale(market, now))
        }
    }

    @Test fun usWeekendsDstChangesAndExchangeClosuresDoNotAgeTheClosingQuote() {
        // Friday/Monday on both sides of the DST changes, then Thanksgiving and its early close.
        for ((close, nextOpen) in listOf(
            "2026-03-06T21:00:00Z" to "2026-03-09T13:30:00Z",
            "2026-10-30T20:00:00Z" to "2026-11-02T14:30:00Z",
            "2026-11-25T21:00:00Z" to "2026-11-27T14:30:00Z",
            "2026-11-27T18:00:00Z" to "2026-11-30T14:30:00Z",
        )) {
            val closingQuote = base.copy(asOf = close, delaySeconds = 15)
            val boundary = Instant.parse(nextOpen).plusSeconds(915)
            assertFalse(close, closingQuote.possiblyStale(Market.US, boundary))
            assertTrue(close, closingQuote.possiblyStale(Market.US, boundary.plusMillis(1)))
        }
    }

    @Test fun hongKongHalfDayFollowedByChristmasAndAWeekendUsesThePreviousNoonClose() {
        val nextOpen = Instant.parse("2026-12-28T01:35:00Z")
        val cutoff = Instant.parse("2026-12-24T03:50:00Z")
        assertFalse(base.copy(asOf = cutoff.toString()).possiblyStale(Market.HK, nextOpen))
        assertTrue(base.copy(asOf = cutoff.minusMillis(1).toString()).possiblyStale(Market.HK, nextOpen))
    }

    @Test fun serverFreshClosingQuoteSurvivesAnUnknownHolidayUntilEnoughTradingTimePasses() {
        val resumed = Instant.parse("2027-01-19T14:31:00Z")
        val closingQuote = QuoteTiming("2027-01-15T21:00:00Z", false, SessionStatus.OPEN, resumed.toEpochMilli(), 15)
        assertFalse(closingQuote.possiblyStale(Market.US, resumed))
        assertTrue(closingQuote.copy(stale = true).possiblyStale(Market.US, resumed))
        assertFalse(closingQuote.possiblyStale(Market.US, resumed.plusSeconds(855)))
        assertTrue(closingQuote.possiblyStale(Market.US, resumed.plusSeconds(855).plusMillis(1)))
    }

    @Test
    fun observesLunchWeekendsPreMarketAndNewYorkDaylightSavingTime() {
        val old = base.copy(asOf = "2026-01-01T00:00:00Z")
        val lunch = Instant.parse("2026-11-24T03:45:00Z")
        assertFalse(old.possiblyStale(Market.A, lunch))
        assertTrue(old.possiblyStale(Market.HK, lunch))
        assertFalse(old.possiblyStale(Market.US, Instant.parse("2026-11-24T13:45:00Z")))
        assertTrue(old.possiblyStale(Market.US, Instant.parse("2026-07-09T13:45:00Z")))
        assertFalse(old.possiblyStale(Market.US, Instant.parse("2026-11-28T16:00:00Z")))
    }

    @Test
    fun cachedSessionExpiresAndTodaysReportedHolidayOverridesRegularHours() {
        val old = base.copy(asOf = open.minusSeconds(1800).toString(), marketStatus = SessionStatus.OPEN)
        assertFalse(old.possiblyStale(Market.A, Instant.parse("2026-11-24T04:00:00Z")))
        val holiday = MarketSession(Market.A, SessionStatus.HOLIDAY, Market.A.timezone, open.toString())
        assertFalse(old.possiblyStale(Market.A, open, holiday))
        assertFalse(old.copy(marketStatus = SessionStatus.HOLIDAY).possiblyStale(Market.A, open))
        assertTrue(old.possiblyStale(Market.A, open.plusSeconds(86400), holiday))
    }

    @Test
    fun widgetKeepsOldestStaleQuoteTimeAcrossCacheRoundTrip() {
        val legacy = wireJson.decodeFromString<WidgetStock>(
            """{"id":"ABC.US","name":"旧快照","changePct":1,"updatedAtMillis":${open.toEpochMilli()}}""",
        )
        assertNull(widgetQuoteWarning(listOf(legacy), open))
        val oldest = open.minusSeconds(3600)
        val stocks = listOf(
            legacy,
            WidgetStock("600000.SH", "A", 2.0, timing = base.copy(asOf = open.minusSeconds(901).toString())),
            WidgetStock("ABC.US", "美", 1.0, timing = base.copy(asOf = oldest.toString(), stale = true)),
            WidgetStock("00001.HK", "港", 0.5, timing = base),
        )
        val cached = wireJson.decodeFromString<List<WidgetStock>>(wireJson.encodeToString(stocks))
        assertEquals("可能过期 · ${formatLocalClock(oldest)}", widgetQuoteWarning(cached, open))
    }
}
