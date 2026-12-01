package com.yupan.stocknews.ui.news

import com.sun.net.httpserver.HttpServer
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.NewsFeed
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.NewsListResponse
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import com.yupan.stocknews.data.serverApi
import com.yupan.stocknews.data.wireJson
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class HotFeedRecoveryTest {
    private val now = Instant.parse("2026-11-25T08:00:00Z")
    private val cached = NewsItem(
        "cached", "旧热点", "来源", now.toString(), false, VerificationStatus.NEWS, 80.0,
        Signal.POSITIVE, "理由", emptyList(),
    )
    private val fresh = cached.copy(id = "live", title = "新热点")

    @Test fun switchingMarketAfterStartupTimeoutRequestsUsNews() {
        recover(market = Market.US) { _, queries ->
            queries.value = queries.value.copy(filters = HotFilters(market = Market.US))
        }
    }

    @Test fun retryOrPullAfterStartupTimeoutReplacesCachedItems() {
        recover(manual = true) { feed, _ -> feed.refresh() }
    }

    @Test fun silentPollAfterStartupTimeoutReplacesCacheWithoutStagingNewItems() {
        recover { feed, _ -> feed.poll() }
    }

    @Test fun anEmptyLivePageAfterTimeoutClearsTheOldList() {
        recover(liveItems = emptyList()) { feed, _ -> feed.poll() }
    }

    private fun recover(
        market: Market? = null,
        manual: Boolean = false,
        liveItems: List<NewsItem> = listOf(fresh),
        trigger: (HotFeed, MutableStateFlow<HotQuery>) -> Unit,
    ) {
        val queriesReceived = CopyOnWriteArrayList<String>()
        val releaseFirst = CountDownLatch(1)
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val cursor = "next".takeIf { liveItems.isNotEmpty() }
        val body = wireJson.encodeToString(NewsListResponse(liveItems, cursor)).toByteArray()
        server.createContext("/v1/news") { exchange ->
            queriesReceived.add(exchange.requestURI.query)
            if (queriesReceived.size == 1) {
                // Hold the first response until the client has observed its read timeout.
                releaseFirst.await(10, TimeUnit.SECONDS)
                exchange.close()
            } else {
                exchange.responseHeaders.add("Content-Type", "application/json")
                exchange.sendResponseHeaders(200, body.size.toLong())
                exchange.responseBody.use { it.write(body) }
            }
        }
        server.start()
        try {
            val url = "http://127.0.0.1:${server.address.port}/"
            val client = OkHttpClient.Builder().readTimeout(1, TimeUnit.SECONDS).retryOnConnectionFailure(false).build()
            val api = serverApi(url.toHttpUrl(), null, client)
            runBlocking {
                withTimeout(10_000) {
                    val queries = MutableStateFlow(HotQuery(AppSettings(serverUrl = url), HotFilters(), emptyList()))
                    val state = MutableStateFlow(HotUiState())
                    val feed = HotFeed(this, state) { query, pageCursor ->
                        val filters = query.filters
                        try {
                            val page = api.news(filters.market, null, filters.watchlistOnly, filters.includeRumors,
                                filters.sort.wireValue, 20, pageCursor)
                            NewsFeed(page.items, now, DataSource.LIVE, page.nextCursor)
                        } catch (_: SocketTimeoutException) {
                            NewsFeed(listOf(cached), now.minusSeconds(120), DataSource.CACHE)
                        }
                    }
                    val job = launch { feed.collect(queries) }
                    try {
                        assertEquals(listOf(cached), state.first { it.source == HotSource.Cache }.items)
                        releaseFirst.countDown()
                        trigger(feed, queries)
                        val live = state.first { it.source == HotSource.Live }
                        assertEquals(liveItems, live.items)
                        assertNull(live.pendingPage)
                        assertNull(live.error)
                        assertFalse(live.refreshing)
                        assertEquals(market, live.filters.market)
                        assertEquals(cursor, live.nextCursor)
                        assertEquals(now, live.updatedAt)
                        assertEquals(now.takeIf { manual }, live.manualUpdateAt)
                        assertEquals(listOf(null, market?.name), queriesReceived.map {
                            "${url}v1/news?$it".toHttpUrl().queryParameter("market")
                        })
                    } finally {
                        job.cancelAndJoin()
                    }
                }
            }
        } finally {
            releaseFirst.countDown()
            server.stop(0)
        }
    }
}
