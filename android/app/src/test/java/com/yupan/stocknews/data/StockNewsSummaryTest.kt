package com.yupan.stocknews.data

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StockNewsSummaryTest {
    private val now = Instant.parse("2026-11-25T00:00:00Z")
    private val instrument = "NVDA.US"

    @Test fun filteringTheStockTimelineKeepsTheServerOrderAndFirstCopy() {
        val first = story("first", 70.0, secondsAgo = 600)
        val second = story("second", 95.0, secondsAgo = 60)
        val expired = story("expired", 99.0, secondsAgo = 86_401)
        val items = listOf(first, expired, second, first.copy(title = "重复"))
        assertEquals(listOf(first, second), recentStockNews(items, now))
    }

    @Test
    fun recentImportantItemsAreWeightedByImpactAndDeduplicated() {
        val strongest = story("strong", 90.0, Signal.POSITIVE, secondsAgo = 600)
        val opposing = story("opposing", 60.0, Signal.NEGATIVE)
        val summary = summarizeStockNews(
            listOf(
                opposing, strongest, opposing,
                story("irrelevant", 100.0, Signal.NEGATIVE, idRef = "AMD.US"),
                story("old", 99.0, Signal.NEGATIVE, secondsAgo = 86_401),
                story("future", 99.0, Signal.NEGATIVE, secondsAgo = -1),
                story("low", 59.99, Signal.NEGATIVE),
            ),
            instrument,
            now,
        )
        assertEquals("偏利好 · 2 条重要消息", summary.label)
        assertEquals(strongest, summary.mostImportant)
    }

    @Test
    fun closelyBalancedOrNeutralMessagesStayNeutral() {
        val positive = story("positive", 70.0, Signal.POSITIVE)
        val negative = story("negative", 80.0, Signal.NEGATIVE)
        val neutral = story("neutral", 95.0, Signal.NEUTRAL)
        assertEquals("观望 · 2 条重要消息", summarizeStockNews(listOf(positive, negative), instrument, now).label)
        assertEquals("观望 · 1 条重要消息", summarizeStockNews(listOf(neutral), instrument, now).label)
        assertEquals("偏利空 · 1 条重要消息", summarizeStockNews(listOf(negative), instrument, now).label)
    }

    @Test
    fun exactTimeAndImpactCutoffAreIncluded() {
        val edge = story("edge", 60.0, Signal.POSITIVE, secondsAgo = 86_400)
        val malformed = edge.copy(id = "invalid", publishedAt = "unknown")
        assertEquals("偏利好 · 1 条重要消息", summarizeStockNews(listOf(edge, malformed), instrument, now).label)
        val empty = summarizeStockNews(listOf(edge.copy(impactScore = 59.99), malformed), instrument, now)
        assertEquals("近 24 小时无重要消息", empty.label)
        assertNull(empty.mostImportant)
    }

    @Test
    fun aLargeVolumeOfLowImpactNewsDoesNotChangeTheSummary() {
        val lowImpact = List(75) { index -> story("industry-$index", 59.99, Signal.POSITIVE) }
        val important = story("important", 60.0, Signal.NEGATIVE)
        val summary = summarizeStockNews(lowImpact + important, instrument, now)

        assertEquals("偏利空 · 1 条重要消息", summary.label)
        assertEquals(important, summary.mostImportant)
    }

    @Test
    fun anOptionalKnownInstrumentSignalOverridesTheStorySignal() {
        val json = """{"instrument_id":"$instrument","signal":"利空","future_field":42}"""
        val instrumentRef = wireJson.decodeFromString<NewsInstrumentRef>(json)
        val story = story("different", 90.0).copy(instruments = listOf(instrumentRef))
        assertEquals("偏利空 · 1 条重要消息", summarizeStockNews(listOf(story), instrument, now).label)
        assertEquals(instrumentRef, wireJson.decodeFromString<NewsInstrumentRef>(wireJson.encodeToString(instrumentRef)))

        for (unknown in listOf("", ",\"signal\":null", ",\"signal\":\"未来值\"", ",\"signal\":{}")) {
            val ref = wireJson.decodeFromString<NewsInstrumentRef>("""{"instrument_id":"$instrument"$unknown}""")
            assertEquals(Signal.POSITIVE, story.copy(instruments = listOf(ref)).signalFor(instrument))
        }
    }

    @Test
    fun cardReasonUsesOneSentenceWithoutTradeAdviceTerms() {
        val story = story("advice", 82.0).copy(reason = "建议买入。订单需求回升。后续将发布财报。")
        assertEquals("订单需求回升。", story.outlookReason())
        assertEquals(
            "这条消息的影响分最高，为 82 分。",
            story.copy(reason = "建议卖出", summary = "目标价调整", title = "稳赚").outlookReason(),
        )
    }

    private fun story(
        id: String,
        impact: Double,
        direction: Signal = Signal.POSITIVE,
        secondsAgo: Long = 60,
        idRef: String = instrument,
    ) = NewsItem(
        id = id,
        title = "订单更新",
        sourceName = "示例",
        publishedAt = now.minusSeconds(secondsAgo).toString(),
        isRumor = false,
        verificationStatus = VerificationStatus.NEWS,
        impactScore = impact,
        signal = direction,
        reason = "订单数量有所增加。",
        instruments = listOf(NewsInstrumentRef(idRef)),
    )
}
