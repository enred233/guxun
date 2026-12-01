package com.yupan.stocknews.data

import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SparklineTest {
    @Test
    fun requestsOneBatchAndKeepsOnlyRequestedDrawableLines() {
        var request = ""
        val client = OkHttpClient().forSparklines()
        assertEquals(10_000, client.callTimeoutMillis)
        assertEquals(10_000, client.readTimeoutMillis)
        withServer({ path, query ->
            request = "$path?$query"
            200 to """{"items":[
                {"instrument_id":"A","points":[10,11],"prev_close":12,"as_of":"2026-11-25T07:00:00Z"},
                {"instrument_id":"B","points":[]},{"instrument_id":"C","points":[9]},
                {"instrument_id":"X","points":[3,4]}]}"""
        }, client) { api ->
            val lines = requireNotNull(api.fetchSparklines(listOf("A", "B", "C", "D")))
            assertEquals("/v1/quotes/sparklines?ids=A,B,C,D", request)
            assertEquals(QuoteSparkline("A", listOf(10.0, 11.0), 12.0, "2026-11-25T07:00:00Z"), lines.first())
            assertEquals(listOf("A", "C"), lines.map { it.instrumentId })
            assertEquals(listOf(9.0), lines.last().points)
        }
    }

    @Test
    fun olderServerReturnsAnEmptySlot() {
        withServer({ _, _ -> 404 to "{}" }) { api ->
            assertNull(api.fetchSparklines(listOf("A")))
        }
    }
}
