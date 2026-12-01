package com.yupan.stocknews.data

import java.time.Instant
import java.time.temporal.ChronoUnit
import kotlin.math.roundToInt

internal const val STOCK_NEWS_HOURS = 24
private const val IMPORTANT_IMPACT = 60.0
private const val DIRECTION_THRESHOLD = 0.20
private val sentence = Regex("[^。！？!?\\r\\n]+[。！？!?]?")
private val tradeAdviceTerms = listOf("买入", "卖出", "目标价", "稳赚")

data class StockNewsSummary(
    val signal: Signal?,
    val count: Int,
    val mostImportant: NewsItem?,
) {
    val label: String
        get() = signal?.let { "${it.outlookLabel} · $count 条重要消息" } ?: "近 24 小时无重要消息"
}

internal val Signal.outlookLabel: String
    get() = when (this) {
        Signal.POSITIVE -> "偏利好"
        Signal.NEGATIVE -> "偏利空"
        Signal.NEUTRAL -> "观望"
    }

internal fun NewsItem.signalFor(instrumentId: String): Signal =
    instruments.firstOrNull { it.instrumentId == instrumentId }?.signal ?: signal

internal fun NewsItem.outlookReason(): String = sequenceOf(reason, summary, title)
    .filterNotNull()
    .flatMap { text -> sentence.findAll(text).map { it.value.trim() } }
    .firstOrNull { text -> text.isNotBlank() && tradeAdviceTerms.none { it in text } }
    ?: "这条消息的影响分最高，为 ${impactScore.roundToInt()} 分。"

internal fun recentStockNews(items: List<NewsItem>, now: Instant): List<NewsItem> {
    val cutoff = now.minus(STOCK_NEWS_HOURS.toLong(), ChronoUnit.HOURS)
    return items.filter { item ->
        instantOrNull(item.publishedAt)?.let { it in cutoff..now } == true
    }.distinctBy(NewsItem::id)
}

internal fun summarizeStockNews(
    items: List<NewsItem>,
    instrumentId: String,
    now: Instant = Instant.now(),
): StockNewsSummary {
    val important = recentStockNews(items, now).filter { item ->
        item.impactScore.isFinite() && item.impactScore >= IMPORTANT_IMPACT &&
            item.instruments.any { it.instrumentId == instrumentId }
    }
    val mostImportant = important.maxByOrNull(NewsItem::impactScore)
        ?: return StockNewsSummary(null, 0, null)

    val weightedDirection = important.sumOf { item ->
        when (item.signalFor(instrumentId)) {
            Signal.POSITIVE -> item.impactScore
            Signal.NEGATIVE -> -item.impactScore
            Signal.NEUTRAL -> 0.0
        }
    } / important.sumOf(NewsItem::impactScore)
    val signal = when {
        weightedDirection >= DIRECTION_THRESHOLD -> Signal.POSITIVE
        weightedDirection <= -DIRECTION_THRESHOLD -> Signal.NEGATIVE
        else -> Signal.NEUTRAL
    }
    return StockNewsSummary(signal, important.size, mostImportant)
}
