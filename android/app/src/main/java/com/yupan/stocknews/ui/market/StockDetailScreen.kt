package com.yupan.stocknews.ui.market

import android.content.res.Configuration
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSchedule
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.PricePoint
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.QuoteSessionStats
import com.yupan.stocknews.data.StockNewsSummary
import com.yupan.stocknews.data.outlookLabel
import com.yupan.stocknews.data.outlookReason
import com.yupan.stocknews.data.signalFor
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.LoadingBlock
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.news.ImpactBadge
import com.yupan.stocknews.ui.news.NewsCardHeadline
import com.yupan.stocknews.ui.news.NewsSourceAttribution
import com.yupan.stocknews.ui.news.SignalPill
import com.yupan.stocknews.ui.news.credibilityLabel
import com.yupan.stocknews.ui.theme.StockNewsTheme
import java.time.Instant
import java.util.Locale

private val historyRanges = listOf("1d" to "1日", "5d" to "5日", "1m" to "1月", "6m" to "6月", "1y" to "1年")

@Composable
fun StockDetailScreen(
    instrumentId: String,
    instrument: Instrument?,
    quote: Quote?,
    range: String,
    history: PriceHistory?,
    relatedNews: List<NewsItem>,
    historyLoading: Boolean,
    loading: Boolean,
    error: String?,
    onRangeChange: (String) -> Unit,
    onOpenNews: (String) -> Unit,
    onRetry: () -> Unit,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    sessionStats: QuoteSessionStats? = null,
    newsSummary: StockNewsSummary? = null,
    newsCachedAt: Instant? = null,
    newsError: String? = null,
    historyError: String? = null,
    serverQuoteMissing: Boolean = false,
) {
    val colors = MaterialTheme.colorScheme
    val currentHistory = history?.takeIf { it.range == range }
    val currency = quote?.currency ?: instrument?.currency
    val stats = remember(sessionStats, quote, currency) { sessionMetrics(sessionStats, quote, currency) }
    Scaffold(modifier = modifier, topBar = { MarketTopBar(instrument?.displayName ?: instrumentId, onBack) }) { padding ->
        if (loading && instrument == null && quote == null && history == null) {
            LoadingCards(Modifier.padding(padding).padding(16.dp))
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(padding),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 24.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp)
            ) {
                if (error != null) {
                    item("error") {
                        Surface(color = colors.secondaryContainer, contentColor = colors.onSecondaryContainer, shape = RoundedCornerShape(16.dp)) {
                            Row(
                                Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text(error, Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                TextButton(onClick = onRetry) { Text("重试") }
                            }
                        }
                    }
                }
                item("price") { StockPrice(instrument, quote, serverQuoteMissing) }
                item("chart") {
                    Surface(color = colors.surfaceContainerLow, shape = RoundedCornerShape(16.dp)) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            HistoryRangeButtons(range, onRangeChange)
                            when {
                                currentHistory != null && currentHistory.points.isNotEmpty() -> {
                                    PriceChart(
                                        history = currentHistory,
                                        color = historyColor(currentHistory, quote),
                                        modifier = Modifier.fillMaxWidth().height(224.dp),
                                        sessionLabel = MarketSchedule.closedSessionLabel(currentHistory),
                                    )
                                    if (historyError != null) {
                                        Text(historyError, style = MaterialTheme.typography.bodySmall)
                                        TextButton(onClick = onRetry) { Text("重试") }
                                    }
                                }
                                historyLoading -> LoadingBlock(Modifier.fillMaxWidth().height(224.dp))
                                else -> Box(Modifier.fillMaxWidth().height(224.dp), contentAlignment = Alignment.Center) {
                                    val empty = if (range == "1d") "暂无分时数据" else "暂无这段时间的走势"
                                    EmptyState(historyError ?: empty, "重试", onRetry)
                                }
                            }
                        }
                    }
                }
                if (stats.isNotEmpty()) {
                    item("session") { SessionMetrics(stats) }
                }
                item("newsSummary") { StockNewsCard(newsSummary, newsCachedAt, newsError, onRetry) }
                if (relatedNews.isNotEmpty()) {
                    item("relatedTitle") {
                        Text("消息时间线", Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium)
                    }
                }
                items(relatedNews, key = { "news:${it.id}" }) { news ->
                    RelatedHeadline(news, instrumentId, { onOpenNews(news.id) }, Modifier.animateItem())
                }
            }
        }
    }
}

@Composable
private fun StockPrice(instrument: Instrument?, quote: Quote?, serverQuoteMissing: Boolean) {
    val colors = MaterialTheme.colorScheme
    val currency = quote?.currency ?: instrument?.currency
    val timeLine = quote.timeLine(LocalQuoteNow.current)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (instrument != null) {
            MarketCode(instrument.symbol.takeUnless { it == instrument.displayName }, instrument.market)
        }
        Text(
            priceText(quote?.last, currency),
            color = if (timeLine.stale) colors.onSurfaceVariant else colors.onSurface,
            style = MaterialTheme.typography.displaySmall.copy(fontFeatureSettings = "tnum", fontWeight = FontWeight.Medium),
            softWrap = false,
            maxLines = 1
        )
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (quote?.changePct != null) ChangePill(quote.changePct)
            val change = quote?.change
            if (change != null) {
                Text(
                    if (change > 0) "+${priceText(change, currency)}" else priceText(change, currency),
                    style = MaterialTheme.typography.titleSmall.copy(fontFeatureSettings = "tnum"),
                    color = changeColor(change),
                    maxLines = 1
                )
            }
        }
        val quoteStatus = if (serverQuoteMissing) "服务端暂无报价。可能尚未获取首笔行情，或该标的未纳入刷新范围。" else timeLine.text
        Text(quoteStatus, color = colors.onSurfaceVariant,
            style = MaterialTheme.typography.bodySmall.copy(fontFeatureSettings = "tnum"))
        instrument?.cnAccess?.takeIf { it.showInDetails }?.let {
            Text(it.note, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
        }
    }
}

@Composable
private fun HistoryRangeButtons(selectedRange: String, onRangeChange: (String) -> Unit) {
    val colors = MaterialTheme.colorScheme
    Surface(color = colors.surfaceContainer, shape = RoundedCornerShape(8.dp)) {
        Row(
            Modifier.fillMaxWidth().selectableGroup().padding(3.dp),
            horizontalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            for ((range, label) in historyRanges) {
                val selected = range == selectedRange
                Surface(
                    modifier = Modifier.weight(1f).clip(RoundedCornerShape(8.dp)).selectable(
                        selected = selected,
                        onClick = { onRangeChange(range) },
                        role = Role.Tab
                    ),
                    color = if (selected) colors.primaryContainer else Color.Transparent,
                    contentColor = if (selected) colors.onPrimaryContainer else colors.onSurfaceVariant,
                    shape = RoundedCornerShape(8.dp)
                ) {
                    Box(Modifier.heightIn(min = 48.dp).padding(horizontal = 3.dp), contentAlignment = Alignment.Center) {
                        Text(
                            label,
                            style = MaterialTheme.typography.labelLarge,
                            textAlign = TextAlign.Center,
                            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                            maxLines = 1
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun historyColor(history: PriceHistory, quote: Quote?): Color {
    val points = history.points
    val delta = if (history.range == "1d") {
        history.prevClose?.let { previous -> points.last().p - previous } ?: quote?.changePct
    } else {
        points.last().p - points.first().p
    }
    return changeColor(delta)
}

private data class SessionMetric(val name: String, val value: String)

private fun sessionMetrics(
    stats: QuoteSessionStats?,
    quote: Quote?,
    currency: Currency?,
): List<SessionMetric> {
    return listOfNotNull(
        stats?.open?.let { SessionMetric("开盘", priceText(it, currency)) },
        stats?.high?.let { SessionMetric("最高", priceText(it, currency)) },
        stats?.low?.let { SessionMetric("最低", priceText(it, currency)) },
        quote?.prevClose?.let { SessionMetric("昨收", priceText(it, currency)) },
        quote?.volume?.let { SessionMetric("成交量", compactNumber(it)) },
        quote?.turnover?.let { SessionMetric("成交额", compactNumber(it)) }
    )
}

@Composable
private fun SessionMetrics(metrics: List<SessionMetric>) {
    val colors = MaterialTheme.colorScheme
    val columns = if (LocalDensity.current.fontScale >= 1.3f) 2 else 3
    Surface(shape = RoundedCornerShape(16.dp), color = colors.surfaceContainerLow) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("今日行情", style = MaterialTheme.typography.titleMedium)
            for (row in metrics.chunked(columns)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    for (index in 0 until columns) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            row.getOrNull(index)?.let { metric ->
                                Text(metric.name, color = colors.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                                Text(
                                    metric.value,
                                    style = MaterialTheme.typography.titleSmall.copy(fontFeatureSettings = "tnum"),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun StockNewsCard(
    summary: StockNewsSummary?,
    cachedAt: Instant?,
    error: String?,
    onRetry: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Surface(shape = RoundedCornerShape(16.dp), color = colors.surfaceContainer) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("消息面", style = MaterialTheme.typography.titleMedium)
            val timeLabel = listOfNotNull(
                cachedAt?.let { "缓存于 ${chartTime(it.toString(), "MM-dd HH:mm")}" },
                "近 24 小时".takeIf { summary != null && summary.count > 0 },
            ).joinToString(" · ")
            if (timeLabel.isNotEmpty()) {
                Text(timeLabel, color = colors.onSurfaceVariant, style = MaterialTheme.typography.labelMedium)
            }
            if (summary == null && error == null) {
                LoadingBlock(Modifier.fillMaxWidth(0.55f).height(16.dp))
            } else {
                Text(summary?.label ?: "消息暂不可用", style = MaterialTheme.typography.titleMedium)
            }
            summary?.mostImportant?.let { news ->
                Text(news.outlookReason(), color = colors.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
            }
            if (error != null) {
                Text(error, color = colors.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
            }
            if (error != null || cachedAt != null) {
                TextButton(onClick = onRetry) { Text("重试") }
            }
            Text(
                "仅供参考，不构成投资建议",
                color = colors.onSurfaceVariant,
                style = MaterialTheme.typography.labelSmall,
            )
        }
    }
}

@Composable
private fun RelatedHeadline(news: NewsItem, instrumentId: String, onClick: () -> Unit, modifier: Modifier = Modifier) {
    val colors = MaterialTheme.colorScheme
    val signal = news.signalFor(instrumentId)
    val secondary = if (news.unverified) colors.onTertiaryContainer else colors.onSurfaceVariant
    Surface(
        onClick = onClick,
        modifier = modifier.fillMaxWidth(),
        color = if (news.unverified) colors.tertiaryContainer else colors.surfaceContainerLow,
        contentColor = if (news.unverified) colors.onTertiaryContainer else colors.onSurface,
        shape = RoundedCornerShape(16.dp)
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (news.unverified) {
                Text(
                    "未经证实 · 可信度 ${news.credibilityLabel}",
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold
                )
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                SignalPill(signal, label = signal.outlookLabel)
                ImpactBadge(news.impactScore)
                NewsSourceAttribution(
                    news,
                    modifier = Modifier.weight(1f),
                    color = secondary,
                )
            }
            NewsCardHeadline(news)
        }
    }
}

@Preview(name = "走势 · 浅色", widthDp = 390, showBackground = true)
@Preview(name = "走势 · 深色", widthDp = 390, showBackground = true, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun StockChartPreview() {
    val instrument = Instrument("00700.HK", Market.HK, "HKEX", "00700", Currency.HKD, true, "腾讯控股", hkStockConnect = true)
    val quote = Quote(instrument.id, Currency.HKD, "2026-11-24T02:25:00Z", 60, last = 602.5, change = 7.5, changePct = 1.26)
    val points = listOf(596.0, 596.5, 593.0, 598.0, 596.0, 599.5, 598.0, 599.0, 603.0, 602.5)
        .mapIndexed { index, price -> PricePoint(String.format(Locale.ROOT, "2026-11-24T02:%02d:00Z", index * 2), price) }
    StockNewsTheme(dynamicColor = false) {
        Surface {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                StockPrice(instrument, quote, serverQuoteMissing = false)
                Surface(color = MaterialTheme.colorScheme.surfaceContainerLow, shape = RoundedCornerShape(16.dp)) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        HistoryRangeButtons("1d", {})
                        PriceChart(PriceHistory(instrument.id, "1d", points, 595.0), changeColor(quote.changePct), Modifier.fillMaxWidth().height(214.dp))
                    }
                }
            }
        }
    }
}
