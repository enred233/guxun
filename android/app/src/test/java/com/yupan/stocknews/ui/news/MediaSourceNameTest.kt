package com.yupan.stocknews.ui.news

import org.junit.Assert.assertEquals
import org.junit.Test

class MediaSourceNameTest {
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
