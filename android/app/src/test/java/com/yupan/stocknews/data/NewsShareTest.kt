package com.yupan.stocknews.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class NewsShareTest {
    private val article = NewsItem(
        "n", "公司发布季报", "媒体", "2026-11-25T01:00:00Z", false, VerificationStatus.NEWS,
        78.6, Signal.POSITIVE, "利润增长了 8.5%。估值仍有分歧。", emptyList(),
        sourceUrl = "https://press.example/story?id=42",
    )
    private val addresses = listOf("https://relay.example/api", "http://192.168.1.5:8000")
    private val secret = "fixture-only"
    private fun share(item: NewsItem) = newsShareText(item, addresses, listOf(secret, ""))

    @Test
    fun includesOnlyHeadlineSignalRoundedImpactFirstReasonAndOriginalLink() {
        assertEquals("公司发布季报\n利好 · 影响 79\n利润增长了 8.5%。\nhttps://press.example/story?id=42", share(article))
        assertEquals("公司发布季报\n观望 · 影响 79\nWatch results.", share(article.copy(
            signal = Signal.NEUTRAL, reason = "Watch results. Next update tomorrow.", sourceUrl = null,
        )))
    }

    @Test
    fun refusesServerAndCredentialBearingLinksIncludingEncodedRedirects() {
        for (url in listOf(
            "https://RELAY.example:8443/v1/news/n", "http://192.168.1.5:8000/n",
            "https://press.example/?url=https%253A%252F%252Frelay.example%252Fapi",
            "https://press.example/n?access%5Ftoken=other", "https://user:pass@press.example/n",
            "https://press.example/%66ixture-only", "https://press.example/#token=other", "file:///cache/n",
            "https://press.example/relay.example/../story", "https://press.example/%66ixture-only/../story",
        )) assertEquals(share(article.copy(sourceUrl = null)), share(article.copy(sourceUrl = url)))
    }

    @Test
    fun scrubsConnectionValuesEvenWhenCopiedIntoNewsText() {
        val shared = share(article.copy(
            title = "消息来自 RELAY.example 或 https://192.168.1.5:8000/api",
            reason = "记录 %66ixture-only 和 X-Api-Token: another-value。附注。",
        ))
        for (value in listOf("relay.example", "192.168.1.5", secret, "another-value", "附注")) {
            assertFalse(shared.contains(value, ignoreCase = true))
        }
    }
}
