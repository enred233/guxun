package com.yupan.stocknews.data

import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import okhttp3.OkHttpClient

internal class FirstHotRequestTimeout {
    private val pending = AtomicBoolean(true)

    fun clientFor(client: OkHttpClient, foregroundHotPage: Boolean): OkHttpClient {
        if (!foregroundHotPage || !pending.compareAndSet(true, false)) return client
        return client.newBuilder()
            .callTimeout(15, TimeUnit.SECONDS)
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .build()
    }
}
