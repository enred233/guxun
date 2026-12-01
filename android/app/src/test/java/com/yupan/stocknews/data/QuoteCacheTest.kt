package com.yupan.stocknews.data

import java.util.concurrent.atomic.AtomicInteger
import okhttp3.Cache
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class QuoteCacheTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun consecutiveQuoteRequestsBypassEvenAFreshHttpCacheEntry() {
        Cache(folder.newFolder(), 1_000_000).use { cache ->
            val client = OkHttpClient.Builder().cache(cache).addNetworkInterceptor { chain ->
                chain.proceed(chain.request()).newBuilder().header("Cache-Control", "public, max-age=3600").build()
            }.build()
            val calls = AtomicInteger()
            withServer({ _, _ ->
                val price = calls.incrementAndGet()
                val time = "2026-11-25T02:00:00Z"
                200 to """{"as_of":"$time","items":[{"instrument_id":"AAPL.US","currency":"USD","as_of":"$time","delay_seconds":15,"last":$price}]}"""
            }, client) { api ->
                assertEquals(1.0, api.quotes("AAPL.US").items.single().last)
                assertEquals(2.0, api.quotes("AAPL.US").items.single().last)
                assertEquals(2, calls.get())
            }
        }
    }
}
