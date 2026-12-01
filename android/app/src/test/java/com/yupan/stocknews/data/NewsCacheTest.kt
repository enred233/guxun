package com.yupan.stocknews.data

import java.time.Instant
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class NewsCacheTest {
    @get:Rule val folder = TemporaryFolder()
    private val address = "https://example.test/"
    private val now = Instant.parse("2026-11-26T08:00:00Z")
    private val confirmed = NewsItem(
        "story", "简短标题", "来源", now.toString(), true, VerificationStatus.UNVERIFIED,
        80.0, Signal.POSITIVE, "理由", emptyList(), rumorStatus = "confirmed", rumorStatusAt = now.toString(),
    )
    private val withdrawn = confirmed.copy(rumorStatus = "unverified", rumorStatusAt = now.minusSeconds(60).toString())

    @Test fun anOfflineFilterUsesTheVerdictAlreadySeenInDetail() = runBlocking {
        val official = confirmed.copy(id = "official", isRumor = false, verificationStatus = VerificationStatus.NEWS)
        val cache = NewsCache(folder.root)
        val initial = CachedNewsPage(NewsListResponse(listOf(confirmed, official)), now.toString())
        cache.savePage(address, NewsFilter().cacheKey(), initial)
        cache.saveArticle(address, withdrawn.copy(title = "详情标题"), now.plusSeconds(1))
        cache.saveArticle(address, official.copy(rumorStatus = null, rumorStatusAt = null), now.plusSeconds(2))

        val onlyRumors = NewsFilter(onlyRumors = true)
        val saved = requireNotNull(NewsCache(folder.root).readPage(address, onlyRumors.cacheKey()))
        val items = onlyRumors.matchingItems(saved.response.items, followed = null)
        assertEquals(listOf(withdrawn), items)
    }

    @Test fun olderRequestsAndNotificationSnapshotsCannotUndoTheCachedVerdict() = runBlocking {
        val cache = NewsCache(folder.root)
        val key = NewsFilter().cacheKey()
        val oldPage = CachedNewsPage(NewsListResponse(listOf(confirmed)), now.plusSeconds(20).toString(), now.toString())
        cache.saveArticle(address, withdrawn, now.plusSeconds(10))
        cache.savePage(address, key, oldPage)
        cache.saveArticle(address, confirmed)
        assertEquals(listOf(withdrawn), cache.readPage(address, key)?.response?.items)
        assertEquals(withdrawn, cache.readArticle(address, confirmed.id))

        val denied = withdrawn.copy(rumorStatus = "denied")
        val later = now.plusSeconds(30).toString()
        cache.savePage(address, pageKey = null, CachedNewsPage(NewsListResponse(listOf(denied)), later))
        assertEquals(listOf(denied), cache.readPage(address, key)?.response?.items)
        assertEquals(denied, cache.readArticle(address, confirmed.id))
    }
}
