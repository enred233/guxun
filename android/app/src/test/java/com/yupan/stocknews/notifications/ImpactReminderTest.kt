package com.yupan.stocknews.notifications

import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.NewsInstrumentRef
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.RelatedSource
import com.yupan.stocknews.data.RumorResolution
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import com.yupan.stocknews.data.wireJson
import java.time.Duration
import java.time.Instant
import java.time.LocalTime
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ImpactReminderTest {
    @Test
    fun defaultQuietHoursWrapAcrossMidnight() {
        val settings = ImpactReminderPreferences()
        assertEquals(75, settings.threshold)
        assertFalse(settings.enabled)
        assertFalse(settings.isQuietAt(LocalTime.of(22, 59)))
        assertTrue(settings.isQuietAt(LocalTime.of(23, 0)))
        assertTrue(settings.isQuietAt(LocalTime.MIDNIGHT))
        assertFalse(settings.copy(quietEnabled = false).isQuietAt(LocalTime.MIDNIGHT))
        assertTrue(settings.isQuietAt(LocalTime.of(6, 59)))
        assertFalse(settings.isQuietAt(LocalTime.of(7, 0)))
    }

    @Test
    fun sameDayWindowHasExclusiveEndAndEqualTimesDisableQuietHours() {
        val start = LocalTime.of(8, 0)
        val end = LocalTime.of(10, 0)
        val settings = ImpactReminderPreferences(quietStart = start, quietEnd = end)
        assertTrue(settings.isQuietAt(start))
        assertFalse(settings.isQuietAt(end))
        assertFalse(settings.isQuietAt(LocalTime.MIDNIGHT))
        assertFalse(settings.copy(quietEnd = start).isQuietAt(start))
    }

    @Test
    fun notificationUsesWatchedStockAndPreservesSafeReason() {
        val stock = Instrument("NVDA.US", Market.US, "NASDAQ", "NVDA", Currency.USD, true, nameZh = "英伟达")
        val copy = reminderCopy(
            article.copy(
                reason = "新产品需求增长。建议买入。行业竞争可能加剧。",
                instruments = listOf(
                    NewsInstrumentRef("AAPL.US", relevance = 1.0, nameZh = "苹果"),
                    NewsInstrumentRef(stock.id, relevance = 0.8),
                ),
            ),
            watchlist = mapOf(stock.id to stock),
        )
        assertEquals("利好 · 英伟达", copy.title)
        assertEquals("新产品需求增长。行业竞争可能加剧。", copy.body)
    }

    @Test
    fun unverifiedItemIsLabeledAndUsesSafeFallbackForAnAdviceOnlyReason() {
        val copy = reminderCopy(
            article.copy(reason = "Sell now!", isRumor = true, instruments = listOf(NewsInstrumentRef("NVDA.US"))),
            watchlist = emptyMap(),
        )
        assertEquals("传闻 · 利好 · NVDA.US", copy.title)
        assertEquals("打开查看事件影响与来源。", copy.body)
    }

    @Test
    fun eightStoriesForOneStockMakeOneNotificationLedByHighestImpact() {
        val stories = (1..8).map { candidate("news-$it", "NVDA.US", score = 80.0 + it) }
        val batch = requireNotNull(select(stories + stories.first()))

        assertEquals("news-8", batch.primary.news.id)
        assertEquals(8, batch.stories.size)
        assertEquals(1, batch.delivery(now).notificationCount)
        assertEquals(setOf("NVDA.US"), batch.delivery(now).instrumentIds)
    }

    @Test
    fun duplicateEventUsesLinkedReportsAndNormalizedTitle() {
        val lead = candidate("first", "NVDA.US", score = 95.0).copy(
            sourceUrl = "https://example.com/a",
            relatedSources = listOf(RelatedSource("第二来源", now.toString(), "https://example.com/b")),
        )
        val sameUrl = candidate("second", "AAPL.US").copy(sourceUrl = "https://example.com/b")
        val sameTitle = candidate("third", "MSFT.US").copy(title = "ＦＩＲＳＴ！")
        val batch = requireNotNull(select(listOf(sameUrl, sameTitle, lead, lead)))
        assertEquals(listOf("first"), batch.stories.map { it.news.id })
        val seen = lead.eventKeys()
        assertNull(select(listOf(sameUrl, sameTitle), seen = seen, legacy = false, checkedAt = now.plus(Duration.ofDays(2))))
    }

    @Test
    fun cooldownCoversDigestStocksAndAllWatchedReferencesUntilTwoHours() {
        val lead = candidate("lead", "NVDA.US", score = 90.0).copy(instruments = listOf(
            NewsInstrumentRef("NVDA.US"), NewsInstrumentRef("AAPL.US"),
        ))
        val digest = candidate("digest", "MSFT.US")
        val history = listOf(requireNotNull(select(listOf(lead, digest))).delivery(now))
        val almostTwoHoursLater = now.plus(Duration.ofHours(2)).minusSeconds(1)
        val twoHoursLater = now.plus(Duration.ofHours(2))

        val laterStories = listOf(
            candidate("nvidia-later", "NVDA.US", publishedAt = almostTwoHoursLater),
            candidate("apple-later", "AAPL.US", publishedAt = almostTwoHoursLater),
            candidate("microsoft-later", "MSFT.US", publishedAt = almostTwoHoursLater),
        )
        assertNull(select(laterStories, history, checkedAt = almostTwoHoursLater))
        assertEquals(3, requireNotNull(select(laterStories, history, checkedAt = twoHoursLater)).stories.size)
    }

    @Test
    fun hourlyLimitCountsEachBatchOnceAndReopensAfterAnHour() {
        val first = requireNotNull(select(listOf(candidate("lead", "NVDA.US"), candidate("also", "AAPL.US")))).delivery(now)
        val second = requireNotNull(select(listOf(candidate("next", "MSFT.US")), listOf(first))).delivery(now.plusSeconds(1))
        val third = requireNotNull(select(listOf(candidate("another", "TSLA.US")), listOf(first, second))).delivery(now.plusSeconds(2))
        val later = listOf(candidate("later", "AMZN.US"))
        assertNull(select(later, listOf(first, second, third), checkedAt = now.plusSeconds(3599)))
        assertEquals("later", select(later, listOf(first, second, third), checkedAt = now.plusSeconds(3600))?.primary?.news?.id)
    }

    @Test
    fun activationCutoffExcludesExistingNewsAndRejectsUnusableTimestamps() {
        val activated = now.minusSeconds(20)
        val stories = listOf(
            candidate("earlier", "NVDA.US", publishedAt = activated.minusSeconds(1)),
            candidate("at-activation", "AAPL.US", publishedAt = activated),
            candidate("later", "MSFT.US", publishedAt = activated.plusSeconds(1)),
            candidate("future", "TSLA.US", publishedAt = now.plusSeconds(1)),
            candidate("invalid", "AMZN.US").copy(publishedAt = "unknown"),
            candidate("low-score", "META.US", score = 74.0),
        )
        val batch = requireNotNull(select(stories, enabledAt = activated))
        assertEquals("later", batch.primary.news.id)
        assertEquals(1, batch.stories.size)
    }

    @Test
    fun thresholdsApplyAtBoundaryAndAllNewsIncludesMacroStories() {
        val watch = candidate("watch", "NVDA.US", score = 75.0)
        val other = candidate("other", "OTHER", score = 85.0)
        val macro = candidate("macro", "OTHER", score = 85.0).copy(instruments = emptyList())
        val items = listOf(watch, watch.copy(id = "low", impactScore = 74.99), other, macro)
        assertEquals(setOf("watch"), select(items)?.delivery(now)?.newsIds)
        assertEquals(setOf("other", "macro"), select(items, watchlistOnly = false)?.delivery(now)?.newsIds)
    }

    @Test
    fun linkedReportsStaySuppressedWhenThePrimaryChangesAgain() {
        fun poll(stories: List<NewsItem>, seen: Set<String>) = selectReminderBatch(
            stories, setOf("NVDA.US"), now.minusSeconds(60), now, ImpactReminderPreferences(), emptyList(), seen, false,
        )
        val first = candidate("original", "NVDA.US").copy(sourceUrl = "https://example.com/first")
        val seen = poll(listOf(first), emptySet()).seenKeys
        val followup = candidate("second", "NVDA.US").copy(
            sourceUrl = "https://example.com/second",
            relatedSources = listOf(RelatedSource("快讯", now.toString(), first.sourceUrl)),
        )
        val repeated = poll(listOf(followup), seen)
        assertNull(repeated.batch)
        assertNull(poll(listOf(candidate("third", "NVDA.US").copy(sourceUrl = followup.sourceUrl)), repeated.seenKeys).batch)
    }

    @Test
    fun newlyTriggeredAlertMayHaveAnOlderPublicationDate() {
        val rescore = candidate("promoted", "NVDA.US", publishedAt = now.minus(Duration.ofDays(3)))
        assertNull(select(listOf(rescore)))
        assertEquals("promoted", select(listOf(rescore), legacy = false)?.primary?.news?.id)
    }

    @Test
    fun resolutionOverridesOldFlagsAndMissingFieldsKeepOldPresentation() {
        val original = candidate("rumor", "NVDA.US").copy(isRumor = true)
        val json = wireJson.encodeToString(original).dropLast(1)
        assertTrue(original.unverified)
        assertTrue(wireJson.decodeFromString<NewsItem>("$json,\"rumor_status\":\"future\"}").unverified)
        val resolved = wireJson.decodeFromString<NewsItem>(
            """$json,"rumor_status":"denied","rumor_status_at":"2026-11-25T03:20:00Z","alert_reason":"rumor_denied"}""",
        )
        assertFalse(resolved.unverified)
        assertEquals(RumorResolution.DENIED, resolved.resolution)
        assertEquals(resolved.resolution, resolved.alertResolution)
        assertEquals("2026-11-25T03:20:00Z", resolved.rumorStatusAt)
        assertEquals("已辟谣：rumor", reminderCopy(resolved, emptyMap()).title)
    }

    @Test
    fun watchedRumorUpdatesSurviveThresholdCooldownAndDedupOncePerStatus() {
        val original = candidate("rumor", "NVDA.US", score = 82.0)
        val prior = requireNotNull(select(listOf(original))).delivery(now)
        val confirmed = original.copy(impactScore = 42.0, alertReason = "rumor_confirmed", rumorStatus = "confirmed")
        val denied = confirmed.copy(alertReason = "rumor_denied", rumorStatus = "denied")
        fun poll(news: NewsItem, seen: Set<String>) = selectReminderBatch(
            listOf(news), setOf("NVDA.US"), now.minusSeconds(120), now, ImpactReminderPreferences(),
            listOf(prior), seen, legacy = false,
        )
        val update = poll(confirmed, original.eventKeys())
        assertEquals(confirmed, update.batch?.primary?.news)
        assertEquals("传闻已证实：rumor", reminderCopy(confirmed, emptyMap()).title)
        assertNull(poll(confirmed, update.seenKeys).batch)
        assertEquals(denied, poll(denied, update.seenKeys).batch?.primary?.news)
        assertNull(select(listOf(confirmed.copy(instruments = listOf(NewsInstrumentRef("OTHER")))), watchlistOnly = false, legacy = false))
        assertNull(select(listOf(confirmed.copy(alertReason = "score_up")), legacy = false))
    }

    private val now = Instant.parse("2026-11-25T14:01:00Z")

    private fun select(
        stories: List<NewsItem>,
        history: List<ReminderDelivery> = emptyList(),
        checkedAt: Instant = now,
        enabledAt: Instant = now.minus(Duration.ofHours(3)),
        watchlistOnly: Boolean = true,
        seen: Set<String> = emptySet(),
        legacy: Boolean = true,
    ) = selectReminderBatch(
        items = stories,
        watchedIds = setOf("NVDA.US", "AAPL.US", "MSFT.US", "TSLA.US", "AMZN.US", "META.US"),
        enabledAt = enabledAt,
        now = checkedAt,
        preferences = ImpactReminderPreferences(watchlistOnly = watchlistOnly),
        history = history,
        seenKeys = seen,
        legacy = legacy,
    ).batch

    private fun candidate(
        id: String,
        stock: String,
        score: Double = 82.0,
        publishedAt: Instant = now.minusSeconds(10),
        name: String? = null,
    ) = article.copy(
        id = id,
        title = id,
        impactScore = score,
        publishedAt = publishedAt.toString(),
        instruments = listOf(NewsInstrumentRef(stock, nameZh = name)),
    )

    private val article = NewsItem(
        id = "news-test",
        title = "英伟达新品需求增长",
        sourceName = "测试来源",
        publishedAt = "2026-11-25T14:00:00Z",
        isRumor = false,
        verificationStatus = VerificationStatus.NEWS,
        impactScore = 82.0,
        signal = Signal.POSITIVE,
        reason = "新产品需求增长。",
        instruments = emptyList(),
    )
}
