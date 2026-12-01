package com.yupan.stocknews.data

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException

class AlertFeedTest {
    private val since = Instant.parse("2026-11-25T08:00:00Z")

    @Test fun preferredEndpointCarriesWindowScopeAndThreshold() {
        val requests = mutableListOf<Pair<String, String>>()
        withServer({ path, query ->
            requests += path to query
            val body = if (requests.size == 1) """{"items":[],"next_cursor":"more"}""" else """{"items":[]}"""
            200 to body
        }) { api -> assertFalse(api.fetchAlerts(since, 85, false).legacy) }
        val query = "since=$since&min_impact=85&watchlist_only=false"
        assertEquals(listOf("/v1/news/alerts" to query, "/v1/news/alerts" to "$query&cursor=more"), requests)
    }

    @Test fun missingAlertsFallsBackAndPagesWithTheSameScope() {
        val requests = mutableListOf<Pair<String, String>>()
        withServer({ path, query ->
            requests += path to query
            when {
                path.endsWith("/alerts") -> 404 to "{}"
                "cursor=" in query -> 200 to """{"items":[]}"""
                else -> 200 to """{"items":[],"next_cursor":"page2"}"""
            }
        }) { api -> assertTrue(api.fetchAlerts(since, 85, false).legacy) }
        assertEquals(listOf("/v1/news/alerts", "/v1/news", "/v1/news"), requests.map { it.first })
        assertTrue(requests.drop(1).all { "watchlist_only=false" in it.second && "hours=2" in it.second })
    }

    @Test fun missingServerInfoKeepsLegacyConnectionUsable() {
        val paths = mutableListOf<String>()
        withServer({ path, _ ->
            paths += path
            if (path.endsWith("server-info")) 404 to "{}" else 200 to """{"items":[]}"""
        }) { api -> assertEquals(ServerInfo(), api.connectionInfo()) }
        assertEquals(listOf("/v1/server-info", "/v1/watchlist"), paths)
    }

    @Test fun aCursorCycleFailsThePollBeforeItCanAdvanceTheCheckpoint() {
        val queries = mutableListOf<String>()
        withServer({ _, query ->
            queries += query
            val next = if ("cursor=a" in query) "b" else "a"
            200 to """{"items":[],"next_cursor":"$next"}"""
        }) { api ->
            val error = runCatching { api.fetchAlerts(since, 75, true) }.exceptionOrNull()
            assertTrue(error is DataUnavailableException)
        }
        assertEquals(listOf("", "a", "b"), queries.map { it.substringAfter("&cursor=", "") })
    }

    @Test fun serverFailureDoesNotUseLegacyEndpoint() {
        val paths = mutableListOf<String>()
        withServer({ path, _ ->
            paths += path
            503 to "{}"
        }) { api ->
            val error = runCatching { api.fetchAlerts(since, 75, true) }.exceptionOrNull() as HttpException
            assertEquals(503, error.code())
        }
        assertEquals(listOf("/v1/news/alerts"), paths)
    }

}
