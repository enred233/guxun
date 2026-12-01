package com.yupan.stocknews.ui

import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.QuoteSnapshot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StockQuoteStateTest {
    @Test fun anEmptyLiveResponseDoesNotEstablishQuoteScope() {
        val id = "AAPL.US"
        val empty = QuoteSnapshot(emptyList(), "2026-11-25T15:00:00Z", DataSource.LIVE)
        val missing = StockUiState().withQuoteSnapshot(id, empty)
        assertTrue(missing.serverQuoteMissing)
        assertFalse(missing.withQuoteSnapshot(id, null).serverQuoteMissing)
        assertFalse(missing.withQuoteSnapshot(id, empty.copy(source = DataSource.DEMO)).serverQuoteMissing)

        val price = Quote(id, Currency.USD, empty.asOf, 15, last = 42.0)
        val noPrice = empty.copy(items = listOf(price.copy(last = null)))
        assertFalse(missing.withQuoteSnapshot(id, noPrice).serverQuoteMissing)
        val loaded = missing.withQuoteSnapshot(id, empty.copy(items = listOf(price)))
        assertFalse(loaded.serverQuoteMissing)
        assertEquals(price, loaded.quote)
        val retained = loaded.withQuoteSnapshot(id, empty)
        assertFalse(retained.serverQuoteMissing)
        assertEquals(price.copy(stale = true), retained.quote)
    }
}
