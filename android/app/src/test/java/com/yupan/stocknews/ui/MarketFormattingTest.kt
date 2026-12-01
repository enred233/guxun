package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.SessionStatus
import com.yupan.stocknews.ui.market.changeText
import com.yupan.stocknews.ui.market.priceText
import com.yupan.stocknews.ui.market.QuoteTimeLine
import com.yupan.stocknews.ui.market.timeLine
import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Test

class MarketFormattingTest {
    @Test
    fun keepsMarketPrecisionAndTrailingZeros() {
        assertEquals("1,460.00", priceText(1460.0, Currency.CNY))
        assertEquals("341.600", priceText(341.6, Currency.HKD))
        assertEquals("151.46", priceText(151.456, Currency.USD))
        assertEquals("0.083", priceText(0.083, Currency.HKD))
    }

    @Test
    fun distinguishesMissingChangeFromUnchangedPrice() {
        assertEquals("—", changeText(null))
        assertEquals("0.00%", changeText(0.0))
        assertEquals("-0.70%", changeText(-0.7))
    }

    @Test
    fun quotesUseSourceTimeAndKnownMarketDelay() {
        val now = Instant.parse("2026-11-25T07:00:00Z")
        val zone = ZoneId.of("Asia/Shanghai")
        val quote = Quote("600519.SH", Currency.CNY, now.toString(), 5, marketStatus = SessionStatus.OPEN,
            receivedAtMillis = now.toEpochMilli())
        assertEquals(QuoteTimeLine("实时 · 15:00:00"), quote.timeLine(now, displayZone = zone))
        val hk = quote.copy(instrumentId = "00700.HK", currency = Currency.HKD, asOf = "2026-11-25T06:45:00Z", delaySeconds = 900)
        assertEquals(QuoteTimeLine("延迟15分 · 14:45"), hk.timeLine(now, displayZone = zone))
        val stale = hk.copy(asOf = "2026-11-25T06:31:00Z", marketStatus = SessionStatus.CLOSED, stale = true)
        assertEquals(QuoteTimeLine("可能过期 · 14:31", true), stale.timeLine(now, displayZone = zone))
    }

    @Test
    fun usOvernightQuoteUsesDeviceClockAndNewYorkClosingDate() {
        val zone = ZoneId.of("Asia/Shanghai")
        val now = Instant.parse("2026-11-25T19:31:24Z")
        val quote = Quote("AAPL.US", Currency.USD, now.toString(), 15, marketStatus = SessionStatus.OPEN,
            receivedAtMillis = now.toEpochMilli())
        assertEquals(QuoteTimeLine("实时 · 03:31:24"), quote.timeLine(now, displayZone = zone))
        val close = Instant.parse("2026-11-25T21:00:00Z")
        val closed = quote.copy(asOf = close.toString(), marketStatus = SessionStatus.POST, receivedAtMillis = close.toEpochMilli())
        assertEquals(QuoteTimeLine("已收盘 · 11-25"), closed.timeLine(close, displayZone = zone))
    }
}
