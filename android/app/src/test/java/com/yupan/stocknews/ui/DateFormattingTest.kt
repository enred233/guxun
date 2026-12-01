package com.yupan.stocknews.ui

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DateFormattingTest {
    private val now = Instant.parse("2026-11-24T10:00:00Z")

    @Test
    fun showsRecentTimeInChinese() {
        assertEquals("刚刚", formatRelativeTime("2026-11-24T09:59:39Z", now))
        assertEquals("12分钟前", formatRelativeTime("2026-11-24T09:48:00Z", now))
        assertEquals("2小时前", formatRelativeTime("2026-11-24T16:00:00+08:00", now))
        assertEquals("1天前", formatRelativeTime("2026-11-23T09:59:00Z", now))
    }

    @Test
    fun handlesFutureAndInvalidTimestamps() {
        assertEquals("刚刚", formatRelativeTime("2026-11-24T10:02:00Z", now))
        assertEquals("时间未知", formatRelativeTime("未知", now))
        assertNull(parseTimestamp(""))
    }
}
