package com.yupan.stocknews.data

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class MarketDigestTest {
    private val now = Instant.parse("2026-11-25T00:45:00Z")
    private fun sessions(status: String, asOf: Instant = now) =
        """{"markets":[{"market":"A","status":"$status","timezone":"Asia/Shanghai","as_of":"$asOf"}]}"""

    @Test fun parsesTodayBeforeOpenAndLimitsNotificationAndPage() {
        val requests = mutableListOf<Pair<String, String>>()
        val items = (1..6).joinToString { id ->
            """{"news_id":"$id","title":"新闻$id","signal":"观望","impact_score":72,"is_rumor":true,"rumor_status":"confirmed"}"""
        }
        withServer({ path, query ->
            requests += path to query
            if (path.endsWith("market-status")) 200 to sessions("closed") else 200 to """
                {"kind":"morning","as_of":"$now","headline":"隔夜市场回顾",
                 "markets":[{"market":"US","label":"纳斯达克","change_pct":-0.82}],"items":[$items],"future":true}
            """.trimIndent()
        }) { api ->
            val report = requireNotNull(api.fetchTradingDigest(DigestKind.MORNING, now))
            assertEquals(listOf(MoodIndex(Market.US, "纳斯达克", -0.82)), report.markets)
            assertEquals(listOf("1", "2", "3", "4", "5"), report.items.map { it.newsId })
            assertEquals(listOf("隔夜市场回顾", "传闻已证实 · 新闻1", "传闻已证实 · 新闻2", "传闻已证实 · 新闻3"), report.notificationText().lines())
            assertEquals(report, wireJson.decodeFromString<MarketDigest>(wireJson.encodeToString(report)))
        }
        assertEquals(listOf("/v1/market-status" to "", "/v1/digest" to "kind=morning&market=A"), requests)
    }

    @Test fun holidayMissingOrStaleCalendarSkipsDigestAndWeekendSkipsAllRequests() {
        for (calendar in listOf(sessions("holiday"), sessions("closed", now.minusSeconds(86_400)), """{"markets":[]}""")) {
            val paths = mutableListOf<String>()
            withServer({ path, _ -> paths += path; 200 to calendar }) { api ->
                assertNull(api.fetchTradingDigest(DigestKind.CLOSE, now))
                assertNull(api.fetchTradingDigest(DigestKind.CLOSE, Instant.parse("2026-11-28T07:10:00Z")))
            }
            assertEquals(listOf("/v1/market-status"), paths)
        }
    }

    @Test fun missingDigestSkipsSilentlyAndPreviousDateIsNeverDelivered() {
        for (reply in listOf(404 to "{}", 200 to "{}", 200 to """{"kind":"close","headline":"昨天","as_of":"2026-11-24T07:10:00Z"}""")) {
            withServer({ path, _ -> if (path.endsWith("market-status")) 200 to sessions("closed") else reply }) { api ->
                assertNull(api.fetchTradingDigest(DigestKind.CLOSE, now))
            }
        }
    }
}
