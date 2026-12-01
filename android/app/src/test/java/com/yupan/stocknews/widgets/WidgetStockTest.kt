package com.yupan.stocknews.widgets

import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.SessionStatus
import com.yupan.stocknews.data.wireJson
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class WidgetStockTest {
    private val now = Instant.parse("2026-11-25T02:15:00Z")
    private val instrument = Instrument("00700.HK", Market.HK, "HKEX", "00700", Currency.HKD, true)
    private val wire = """{"instrument_id":"00700.HK","currency":"HKD","last":341.125,"as_of":"2026-11-25T02:00:00Z","delay_seconds":900,"market_status":"open","stale":false}"""
    private val quote = wireJson.decodeFromString<Quote>(wire).copy(receivedAtMillis = now.toEpochMilli())

    @Test
    fun cachedWidgetPricesCarryAllFourQuoteStatesEvenWithoutPercentageChange() {
        val quotes = listOf(
            quote.copy(asOf = now.toString(), delaySeconds = 5),
            quote,
            quote.copy(marketStatus = SessionStatus.CLOSED),
            quote.copy(marketStatus = SessionStatus.CLOSED, stale = true),
        )
        val items = quotes.map { instrument.widgetStock(it, null, null, now) }
        val snapshot = WidgetSnapshot("test", now.toString(), items)
        val cached = wireJson.decodeFromString<WidgetSnapshot<WidgetStock>>(wireJson.encodeToString(snapshot)).items

        assertEquals(listOf("实时", "延迟", "已收盘", "可能过期"), cached.map { it.freshness(now)?.label })
        assertEquals(quotes.map { it.timing }, cached.map { it.timing })
        assertEquals(341.125, cached[1].last!!, 0.0)
        assertEquals(Currency.HKD, cached[1].currency)
        assertNull(cached[1].changePct)
        // The display ages the original quote even if no new data has been written.
        assertEquals("延迟", cached[1].freshness(now.plusSeconds(900))?.label)
        assertEquals("可能过期", cached[1].freshness(now.plusSeconds(901))?.label)
    }

    @Test
    fun missingOrPricelessResponseKeepsOriginalPriceTimeAndCanRecover() {
        val saved = instrument.widgetStock(quote, null, null, now)
        val later = now.plusSeconds(60)
        for (missing in listOf(null, quote.copy(last = null, changePct = 9.0, asOf = later.toString()))) {
            val kept = instrument.widgetStock(missing, saved, now, later)
            assertEquals(saved.copy(timing = quote.timing.copy(stale = true)), kept)
            assertEquals("可能过期", kept.freshness(later)?.label)
            val recovered = instrument.widgetStock(quote.copy(last = 342.0), kept, now, later)
            assertEquals("延迟", recovered.freshness(later)?.label)
            assertEquals(342.0, recovered.last!!, 0.0)
        }
    }

    @Test
    fun legacySnapshotWithUnknownTimingAndEmptyNewRowDoNotClaimRealtime() {
        val legacy = wireJson.decodeFromString<WidgetStock>("""{"id":"00700.HK","name":"旧快照","changePct":0.5}""")
        assertEquals("可能过期", instrument.widgetStock(null, legacy, now, now).freshness(now)?.label)
        assertEquals("可能过期", legacy.copy(timing = quote.timing.copy(asOf = "?")).freshness(now)?.label)
        assertNull(instrument.widgetStock(null, null, null, now).freshness(now))
    }
}
