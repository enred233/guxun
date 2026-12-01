package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.MarketMood
import kotlinx.coroutines.flow.MutableStateFlow

internal class MarketMoodFeed {
    private var server: String? = null
    private var latest = MutableStateFlow<MarketMood?>(null)

    fun forServer(address: String?): MutableStateFlow<MarketMood?> {
        if (server != address) {
            server = address
            latest = MutableStateFlow(null)
        }
        return latest
    }
}

internal fun MutableStateFlow<MarketMood?>.finishMoodPoll(result: Result<MarketMood?>) {
    result.getOrNull()?.let { value = it }
}
