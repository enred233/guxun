package com.yupan.stocknews.ui.news

import org.junit.Assert.assertEquals
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.wireJson
import org.junit.Test

class MediaSourceNameTest {
    @Test
    fun keepsCustomAttributionOnPrimaryAndRelatedLabels() {
        val item = wireJson.decodeFromString<NewsItem>("""{
            "id":"rss", "title":"消息", "published_at":"2026-12-01T00:00:00Z", "source_name":"财联社电报",
            "source_type":"custom_rss", "is_rumor":false, "verification_status":"news",
            "impact_score":50, "signal":"观望", "reason":"待核实", "instruments":[],
            "related_sources":[{"source_name":"CNBC Top News","source_type":"custom_rss","published_at":"2026-12-01T00:00:00Z"}]
        }""")
        assertEquals("自定义订阅 · 财联社电报", item.displaySourceName)
        val related = item.relatedSources.single()
        assertEquals("自定义订阅 · CNBC Top News", mediaSourceName(related.sourceName, related.sourceType))
    }

    @Test
    fun usesPublisherNameForKnownCollectionFeeds() {
        assertEquals("雅虎财经", mediaSourceName("Yahoo Finance NVDA"))
        assertEquals("雅虎财经", mediaSourceName(" yahoo finance AAPL "))
        assertEquals("CNBC", mediaSourceName("CNBC Top News"))
        assertEquals("CNBC", mediaSourceName("CNBC Technology"))
        assertEquals("财联社", mediaSourceName("财联社电报"))
        assertEquals("东方财富", mediaSourceName("东方财富个股新闻"))
    }

    @Test
    fun preservesOtherSourcesAndAlreadyNormalizedNames() {
        listOf("公司公告", "新浪全球快讯", "CNBCReporter", "雅虎财经", "CNBC", "财联社", "东方财富")
            .forEach { assertEquals(it, mediaSourceName(it)) }
    }
}
