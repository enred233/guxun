package com.yupan.stocknews.data

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StockIntradayTest {
    @Test
    fun tencentUsesNewestDayWithValidPricesAndItsPreviousClose() {
        val raw = """
            {"data": {"sh600519": {"data": [
                {"date": "20261123", "prec": "9", "data": ["0930 10 50"]},
                {"date": "20261125", "prec": "12", "data": ["0930 0 0", "0961 13 50"]},
                {"date": "20261124", "prec": "10", "data": ["1500 12 200", "bad", "0930 11 50"]}
            ]}}}
        """.trimIndent()

        val history = requireNotNull(parseTencentIntraday(raw, "600519.SH", "sh600519", Market.A))
        assertEquals(Currency.CNY, history.currency)
        assertEquals(10.0, history.prevClose)
        assertEquals(
            listOf(PricePoint("2026-11-24T01:30:00Z", 11.0), PricePoint("2026-11-24T07:00:00Z", 12.0)),
            history.points,
        )
    }

    @Test
    fun yahooKeepsOnlyLatestUsSessionAndUsesPriorSessionClose() {
        val times = listOf(
            "2026-11-23T20:55:00Z",
            "2026-11-24T14:30:00Z",
            "2026-11-24T20:55:00Z",
            "2026-11-25T14:30:00Z",
        ).joinToString(",") { Instant.parse(it).epochSecond.toString() }
        val raw = """
            {"chart": {"result": [{"timestamp": [$times], "indicators": {
                "quote": [{"close": [100.0, 105.0, 107.0, null]}]
            }}]}}
        """.trimIndent()

        val history = requireNotNull(parseYahooIntraday(raw, "NVDA.US"))
        assertEquals(Currency.USD, history.currency)
        assertEquals(100.0, history.prevClose)
        assertEquals(listOf(105.0, 107.0), history.points.map(PricePoint::p))
    }

    @Test
    fun closeLabelUsesExchangeDateAndIgnoresLunchBreak() {
        val china = PriceHistory(
            "600519.SH", "1d", listOf(PricePoint("2026-11-24T03:30:00Z", 100.0)),
        )
        assertNull(MarketSchedule.closedSessionLabel(china, Instant.parse("2026-11-24T04:00:00Z")))
        assertEquals("11-24 收盘", MarketSchedule.closedSessionLabel(china, Instant.parse("2026-11-24T08:00:00Z")))
        assertEquals("11-24 收盘", MarketSchedule.closedSessionLabel(china, Instant.parse("2026-11-24T18:00:00Z")))

        val us = PriceHistory("NVDA.US", "1d", listOf(PricePoint("2026-11-24T21:00:00Z", 100.0)))
        assertEquals("11-24 收盘", MarketSchedule.closedSessionLabel(us, Instant.parse("2026-11-25T00:00:00Z")))
    }
}
