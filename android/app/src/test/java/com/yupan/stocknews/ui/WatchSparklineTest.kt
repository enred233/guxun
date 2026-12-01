package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.QuoteSparkline
import com.yupan.stocknews.data.SessionStatus
import java.time.Instant
import java.time.LocalDate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WatchSparklineTest {
    private val friday = QuoteSparkline("000001.SH", listOf(10.0, 11.0), asOf = "2026-11-20T07:00:00Z")

    @Test fun repeatedFailuresOnlyMoveTheRetryDeadline() {
        val loaded = CachedSparkline().refreshed(friday, failed = false, nowMs = 1000)
        assertFalse(loaded.isDue(300_999))
        assertTrue(loaded.isDue(301_000))
        val failed = loaded.refreshed(null, failed = true, nowMs = 301_000)
            .refreshed(null, failed = true, nowMs = 361_000)
        assertEquals(loaded.lastSuccessMs, failed.lastSuccessMs)
        assertEquals(friday, failed.line)
        assertFalse(failed.isDue(420_999))
        assertTrue(failed.isDue(421_000))
        val missing = failed.refreshed(null, failed = false, nowMs = 421_000)
        assertNull(missing.line)
        val recovered = missing.refreshed(friday, failed = false, nowMs = 481_000)
        assertEquals(481_000L, recovered.lastSuccessMs)
        assertNull(recovered.retryAtMs)
    }

    @Test fun fridayLineRemainsCurrentOverTheWeekendAndIsDatedWhenMondayOpens() {
        fun display(now: String, session: MarketSession? = null) =
            requireNotNull(friday.forDisplay(Market.A, Instant.parse(now), session))
        assertNull(display("2026-11-22T04:00:00Z").previousDate)
        assertNull(display("2026-11-23T01:29:59Z").previousDate)
        assertEquals(LocalDate.parse("2026-11-20"), display("2026-11-23T01:30:00Z").previousDate)
        val holiday = MarketSession(Market.A, SessionStatus.HOLIDAY, Market.A.timezone, "2026-11-23T01:30:00Z")
        assertNull(display("2026-11-23T05:00:00Z", holiday).previousDate)
        assertNull(display("2026-11-24T01:29:59Z", holiday).previousDate)
    }

    @Test fun usLinesUseTheExchangeDateAndUndatedOrFutureLinesAreHidden() {
        val now = Instant.parse("2026-11-25T01:00:00Z") // November 24 in New York
        val line = friday.copy(instrumentId = "NVDA.US", asOf = "2026-11-24T20:59:00Z")
        assertNull(requireNotNull(line.forDisplay(Market.US, now, null)).previousDate)
        for (invalid in listOf(null, "invalid", "2026-11-26T05:00:00Z")) {
            assertNull(line.copy(asOf = invalid).forDisplay(Market.US, now, null))
        }
    }
}
