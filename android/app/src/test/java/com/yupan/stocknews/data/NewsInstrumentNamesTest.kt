package com.yupan.stocknews.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class NewsInstrumentNamesTest {
    @Test
    fun `a published name takes precedence over a lookup`() {
        val reference = NewsInstrumentRef("GPN.US", nameZh = " 环球支付 ")

        assertEquals("环球支付", reference.newsDisplayName("Global Payments"))
    }

    @Test
    fun `blank names and code placeholders use the lookup or the code`() {
        for (placeholder in listOf(null, "  ", "gpn", " GPN.US ")) {
            val reference = NewsInstrumentRef("GPN.US", nameZh = placeholder)

            assertNull(reference.reportedName)
            assertEquals("Global Payments", reference.newsDisplayName("Global Payments"))
            assertEquals("GPN", reference.newsDisplayName(null))
        }
        assertEquals("BRK.B", NewsInstrumentRef("BRK.B.US").newsDisplayName(null))
    }

    @Test
    fun `the lookup prefers Chinese then shortens the English listing name`() {
        assertEquals("环球支付", instrument.copy(nameZh = " 环球支付 ").newsDisplayName())
        assertEquals("Global Payments", instrument.newsDisplayName())
        assertEquals("Global Payments", instrument.copy(nameZh = "GPN").newsDisplayName())
        assertEquals(
            "Global Payments",
            instrument.copy(nameEn = "Global Payments, Inc. - Class A Common Stock").newsDisplayName(),
        )
        assertEquals("Global Payments ETF", instrument.copy(nameEn = "Global Payments ETF").newsDisplayName())
        assertNull(instrument.copy(nameEn = "  ").newsDisplayName())
        assertNull(instrument.copy(nameZh = "gpn", nameEn = "GPN Common Stock").newsDisplayName())
    }

    @Test
    fun `the abbreviation keeps recognizable company names and interior acronyms`() {
        val aon = instrument.copy(id = "AON.US", symbol = "AON", nameEn = "Aon plc Class A Ordinary Shares (Ireland)")

        assertEquals("Aon plc", aon.newsDisplayName())
        assertEquals("Example ADR Services", instrument.copy(nameEn = "Example ADR Services plc").newsDisplayName())
    }

    private val instrument = Instrument(
        id = "GPN.US",
        market = Market.US,
        exchange = "NYSE",
        symbol = "GPN",
        currency = Currency.USD,
        tradableForMainland = true,
        nameEn = "Global Payments Inc. Common Stock",
    )
}
