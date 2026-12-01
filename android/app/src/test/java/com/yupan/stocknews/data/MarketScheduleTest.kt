package com.yupan.stocknews.data

import java.time.Instant
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MarketScheduleTest {
    @Test
    fun respectsAsiaLunchBreakAndOpeningBoundaries() {
        val beforeOpen = schedule("2026-11-24T01:29:59Z")
        assertEquals(SessionStatus.PRE, beforeOpen.getValue(Market.A).status)
        assertEquals(SessionStatus.PRE, beforeOpen.getValue(Market.HK).status)
        val beforeHongKongLunch = schedule("2026-11-24T03:59:59Z")
        assertEquals(SessionStatus.CLOSED, beforeHongKongLunch.getValue(Market.A).status)
        assertEquals(SessionStatus.OPEN, beforeHongKongLunch.getValue(Market.HK).status)
        val afterLunch = schedule("2026-11-24T05:00:00Z")
        assertEquals(SessionStatus.OPEN, afterLunch.getValue(Market.A).status)
        assertEquals(SessionStatus.OPEN, afterLunch.getValue(Market.HK).status)
    }

    @Test
    fun usesNewYorkDaylightSavingTimeAndDoesNotInferHolidays() {
        assertEquals(SessionStatus.PRE, schedule("2026-11-24T13:30:00Z").getValue(Market.US).status)
        assertEquals(SessionStatus.OPEN, schedule("2026-07-09T13:30:00Z").getValue(Market.US).status)
        assertTrue(schedule("2026-11-28T15:00:00Z").values.all { it.status == SessionStatus.CLOSED })
        assertEquals(SessionStatus.OPEN, schedule("2026-12-25T15:00:00Z").getValue(Market.US).status)
        val estimate = schedule("2026-11-24T14:30:00Z").getValue(Market.US)
        assertTrue(estimate.estimated)
        val encoded = Json.encodeToString(estimate)
        assertTrue("estimated" !in encoded)
        assertEquals(estimate.copy(estimated = false), Json.decodeFromString<MarketSession>(encoded))
    }

    private fun schedule(utc: String) = MarketSchedule.estimate(Instant.parse(utc)).associateBy(MarketSession::market)
}
