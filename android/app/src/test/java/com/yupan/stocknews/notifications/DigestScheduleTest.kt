package com.yupan.stocknews.notifications

import com.yupan.stocknews.data.DigestKind
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DigestScheduleTest {
    @Test fun shanghaiClockSelectsTheCorrectEditionAcrossUtcMidnight() {
        val now = Instant.parse("2026-11-24T22:00:00Z")
        assertEquals(Instant.parse("2026-11-25T00:45:00Z"), nextDigestAt(DigestKind.MORNING, now))
        assertEquals(Instant.parse("2026-11-25T07:10:00Z"), nextDigestAt(DigestKind.CLOSE, now))
        assertFalse(ImpactReminderPreferences().morningEnabled)
        assertFalse(ImpactReminderPreferences().closeEnabled)
    }

    @Test fun fifteenMinuteGraceIncludesBoundaryThenSkipsWeekend() {
        val friday = Instant.parse("2026-11-27T07:10:00Z")
        val deadline = friday.plusSeconds(900)
        assertTrue(inDigestWindow(friday, friday.minusSeconds(900)))
        assertFalse(inDigestWindow(friday, friday.minusSeconds(901)))
        assertTrue(inDigestWindow(friday, deadline))
        assertFalse(inDigestWindow(friday, deadline.plusMillis(1)))
        assertEquals(friday, nextDigestAt(DigestKind.CLOSE, deadline))
        val monday = Instant.parse("2026-11-30T07:10:00Z")
        assertEquals(monday, nextDigestAt(DigestKind.CLOSE, deadline.plusMillis(1)))
        assertEquals(monday, nextDigestAt(DigestKind.CLOSE, Instant.parse("2026-11-29T01:00:00Z")))
    }
}
