package com.yupan.stocknews.ui

import androidx.lifecycle.SavedStateHandle
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.RumorResolution
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import com.yupan.stocknews.data.wireJson
import com.yupan.stocknews.data.withServer
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Test

class NewsDetailLinkTest {
    @Test fun consecutiveLinksToTheOpenStoryReloadItsTitleAndRumorResolution() {
        val initial = NewsItem("story", "初报", "来源", "2026-11-25T02:00:00Z", true,
            VerificationStatus.UNVERIFIED, 80.0, Signal.NEUTRAL, "理由", emptyList())
        val latest = AtomicReference(initial)
        withServer({ path, _ ->
            if (path == "/v1/news/story") 200 to wireJson.encodeToString(latest.get()) else 404 to "{}"
        }) { api ->
            withTimeout(5_000) {
                val handle = SavedStateHandle()
                val displayed = MutableStateFlow<NewsItem?>(null)
                val job = launch {
                    newsDetailLoads(flowOf(AppSettings()), handle.newsDetailRefresh, MutableStateFlow(0))
                        .collectLatest { displayed.value = api.newsDetail(initial.id) }
                }
                try {
                    displayed.first { it == initial }
                    val updated = initial.copy(title = "后续报道")
                    for (revision in listOf(updated, updated.copy(rumorStatus = "denied"))) {
                        latest.set(revision)
                        AppRoutes.openDetail("news/story", "news/story", handle) { error("Duplicate navigation") }
                        displayed.first { it == revision }
                    }
                    assertEquals(RumorResolution.DENIED, displayed.value?.resolution)
                } finally {
                    job.cancelAndJoin()
                }
            }
        }
    }

    @Test fun aDifferentStoryNavigatesAndAnAlreadyOpenStockKeepsItsRoute() {
        val handle = SavedStateHandle()
        val destinations = mutableListOf<String>()
        AppRoutes.openDetail("news/other", "news/story", handle, destinations::add)
        AppRoutes.openDetail("stock/ABC.US", "stock/ABC.US", handle, destinations::add)
        assertEquals(listOf("news/other"), destinations)
        assertEquals(0, handle.newsDetailRefresh.value)
    }
}
