package com.yupan.stocknews.data

import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.market.staleLabel
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TencentQuotesTest {
    @Test fun mainlandFallbackStaleAfterFifteenMinutesAndFiveSeconds() =
        assertStaleBoundary("600519.SH", Market.A, "2026-11-25T02:00:00Z", 5)

    @Test fun hongKongFallbackStaleAfterThirtyMinutes() =
        assertStaleBoundary("00700.HK", Market.HK, "2026-11-25T02:00:00Z", 900)

    @Test fun usFallbackStaleAfterFifteenMinutesAndFifteenSeconds() =
        assertStaleBoundary("NVDA.US", Market.US, "2026-11-24T15:00:00Z", 15)

    private fun assertStaleBoundary(id: String, market: Market, timestamp: String, delaySeconds: Int) {
        // qt.gtimg.cn snapshots from Nov 25. Only the local clocks were moved to 10:00,
        // so both sides of each boundary fall inside a continuous trading session.
        val raw = requireNotNull(javaClass.getResource("/tencent-quotes.txt")).readText()
        val quote = TencentQuotes.parse(raw, listOf(id)).single().quote
        val asOf = Instant.parse(timestamp)
        val boundary = asOf.plusSeconds(900L + delaySeconds)
        assertEquals(timestamp, quote.asOf)
        assertEquals(delaySeconds, quote.delaySeconds)
        assertNull(quote.timing.staleLabel(market, boundary))
        assertEquals("可能过期 · ${formatLocalClock(asOf)}", quote.timing.staleLabel(market, boundary.plusSeconds(1)))
    }

    @Test
    fun mapsSupportedExchangeIds() {
        assertEquals("sh600519", TencentQuotes.symbolFor("600519.SH"))
        assertEquals("sz000001", TencentQuotes.symbolFor("000001.SZ"))
        assertEquals("bj830799", TencentQuotes.symbolFor("830799.BJ"))
        assertEquals("bj920799", TencentQuotes.symbolFor("920799.BJ"))
        assertEquals("hk00700", TencentQuotes.symbolFor("00700.HK"))
        assertEquals("sh000001", TencentQuotes.symbolFor("000001.SH"))
        assertEquals("hkHSI", TencentQuotes.symbolFor("HSI.HK"))
        assertEquals("usIXIC", TencentQuotes.symbolFor("IXIC.US"))
        assertEquals("usNVDA", TencentQuotes.symbolFor("nvda.us"))
        assertEquals("usBRK.B", TencentQuotes.symbolFor("BRK.B.US"))
        assertNull(TencentQuotes.symbolFor("700.HK"))
        assertNull(TencentQuotes.symbolFor("ETH.CRYPTO"))
        assertNull(TencentQuotes.symbolFor("abc?another=quote.US"))
    }

    @Test
    fun parsesDifferentTimezonesAndMarketUnits() {
        val raw = listOf(
            row("sh600519", "贵州茅台", "1460.00", "1439.00", "1425.00", "20261124161452",
                "21.00", "1.46", "1463.26", "1420.00", "1460.00/42924/6214192454", "42924", "621419"),
            row("hk00700", "腾讯控股", "341.600", "344.000", "352.000", "2026/11/24 16:08:15",
                "-2.400", "-0.70", "353.000", "340.000", "341.600", "29393105.0", "10123426303.240"),
            row("usNVDA", "英伟达", "152.24", "165.05", "159.10", "2026-11-24 10:28:59",
                "-12.81", "-7.76", "159.92", "151.80", "USD", "120067727", "18693607934"),
        ).joinToString("\r\n")
        val decoded = raw.toByteArray(TencentQuotes.charset).toString(TencentQuotes.charset)
        val (mainland, hongKong, unitedStates) = TencentQuotes.parse(
            decoded, listOf("600519.SH", "00700.HK", "NVDA.US"),
        )

        assertTrue(decoded.contains("腾讯控股"))
        assertEquals("2026-11-24T08:14:52Z", mainland.quote.asOf)
        assertEquals(Currency.CNY, mainland.quote.currency)
        assertEquals(1460.0, mainland.quote.last)
        assertEquals(1439.0, mainland.quote.prevClose)
        assertEquals(21.0, mainland.quote.change)
        assertEquals(1.46, mainland.quote.changePct)
        assertEquals(4_292_400.0, mainland.quote.volume)
        assertEquals(6_214_192_454.0, mainland.quote.turnover)
        assertEquals(QuoteSessionStats(1425.00, 1463.26, 1420.00), mainland.stats)

        assertEquals("2026-11-24T08:08:15Z", hongKong.quote.asOf)
        assertEquals(Currency.HKD, hongKong.quote.currency)
        assertEquals(341.6, hongKong.quote.last)
        assertEquals(-0.70, hongKong.quote.changePct)
        assertEquals(29_393_105.0, hongKong.quote.volume)
        assertEquals(10_123_426_303.24, hongKong.quote.turnover)
        assertEquals(QuoteSessionStats(352.0, 353.0, 340.0), hongKong.stats)

        assertEquals("2026-11-24T15:28:59Z", unitedStates.quote.asOf)
        assertEquals(Currency.USD, unitedStates.quote.currency)
        assertEquals(152.24, unitedStates.quote.last)
        assertEquals(-7.76, unitedStates.quote.changePct)
        assertEquals(120_067_727.0, unitedStates.quote.volume)
        assertEquals(18_693_607_934.0, unitedStates.quote.turnover)
        assertEquals(QuoteSessionStats(159.10, 159.92, 151.80), unitedStates.stats)
    }

    @Test
    fun skipsInvalidRowsAndHandlesMissingOptionalFields() {
        val unknown = """v_hk00700="";"""
        val malformedTimestamp = row("sh600519", "贵州茅台", "10", "9", "10", "bad-date")
        val summerQuote = row("usNVDA", "英伟达", "10.00", "8.00", "0", "2026-7-9 10:00:00")
        val result = TencentQuotes.parse(
            listOf(unknown, malformedTimestamp, summerQuote).joinToString("\n"),
            listOf("00700.HK", "600519.SH", "NVDA.US"),
        ).single()
        assertEquals("2026-07-09T14:00:00Z", result.quote.asOf)
        assertEquals(2.0, result.quote.change)
        assertEquals(25.0, result.quote.changePct)
        assertNull(result.quote.volume)
        assertNull(result.stats.open)
    }

    @Test
    fun fillsMissingOhlcOnlyFromTheSameTradingDate() {
        val current = wireJson.decodeFromString<Quote>(
            """{"instrument_id":"NVDA.US","as_of":"2026-11-24T18:29:00Z","currency":"USD","delay_seconds":15,"open":157.0,"high":null,"low":0}""",
        )
        val source = row("usNVDA", "英伟达", "152.24", "165.05", "159.10", "2026-11-24 10:28:59",
            high = "159.92", low = "151.80")
        val fallback = TencentQuotes.parse(source, listOf("NVDA.US")).single()

        assertEquals(QuoteSessionStats(157.0, 159.92, 151.8), current.sessionStatsWith(fallback))
        assertEquals(
            QuoteSessionStats(157.0, null, null),
            current.copy(asOf = "2026-11-25T18:29:00Z").sessionStatsWith(fallback),
        )
    }

    private fun row(
        symbol: String,
        name: String,
        last: String,
        prior: String,
        open: String,
        time: String,
        change: String = "",
        changePct: String = "",
        high: String = "",
        low: String = "",
        extra: String = "",
        volume: String = "",
        turnover: String = "",
    ): String {
        val fields = Array(38) { "" }
        fields[1] = name
        fields[3] = last
        fields[4] = prior
        fields[5] = open
        fields[30] = time
        fields[31] = change
        fields[32] = changePct
        fields[33] = high
        fields[34] = low
        fields[35] = extra
        fields[36] = volume
        fields[37] = turnover
        return """v_$symbol="${fields.joinToString("~")}";"""
    }
}
