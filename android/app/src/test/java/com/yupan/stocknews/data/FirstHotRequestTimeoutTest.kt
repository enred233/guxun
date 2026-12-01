package com.yupan.stocknews.data

import java.util.concurrent.TimeUnit
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Test

class FirstHotRequestTimeoutTest {
    @Test fun onlyFirstForegroundPageGetsTheLongerConnectionAndReadBudget() {
        val regular = OkHttpClient.Builder().callTimeout(8, TimeUnit.SECONDS)
            .readTimeout(8, TimeUnit.SECONDS).connectTimeout(8, TimeUnit.SECONDS).build()
        val policy = FirstHotRequestTimeout()
        assertSame(regular, policy.clientFor(regular, false))
        val first = policy.clientFor(regular, true)
        assertEquals(15_000, first.callTimeoutMillis)
        assertEquals(15_000, first.connectTimeoutMillis)
        assertEquals(15_000, first.readTimeoutMillis)
        assertSame(regular, policy.clientFor(regular, true))
        assertEquals(8_000, regular.callTimeoutMillis)
    }
}
