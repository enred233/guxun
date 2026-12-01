package com.yupan.stocknews.ui.market

import android.content.res.Configuration
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Info
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Surface
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxState
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.QuoteSparkline
import com.yupan.stocknews.data.SessionStatus
import com.yupan.stocknews.data.StockNewsSummary
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.forDisplay
import com.yupan.stocknews.ui.LoadingBlock
import com.yupan.stocknews.ui.RefreshableList
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.ScrollToTopButton
import com.yupan.stocknews.ui.theme.LocalMarketColors
import com.yupan.stocknews.ui.theme.StockNewsTheme
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WatchlistScreen(
    instruments: List<Instrument>,
    quotes: Map<String, Quote>,
    markets: List<MarketSession>,
    refreshing: Boolean,
    statusMessage: String?,
    onRefresh: () -> Unit,
    onSearch: () -> Unit,
    onOpenStock: (String) -> Unit,
    onRemove: (Instrument, onRemoved: () -> Unit) -> Unit,
    onRestore: (Instrument, Int) -> Unit,
    modifier: Modifier = Modifier,
    sparklines: Map<String, QuoteSparkline> = emptyMap(),
    newsSummaries: Map<String, StockNewsSummary> = emptyMap(),
    newsFromCache: Boolean = false,
    newsUnavailable: Boolean = false,
    showQuoteWarning: Boolean = false,
    onDismissQuoteWarning: () -> Unit = {},
) {
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    Scaffold(
        modifier = modifier,
        topBar = {
            Column {
                MarketTopBar("自选") {
                    ScrollToTopButton(listState)
                    IconButton(onClick = onSearch) {
                        Icon(Icons.Default.Add, contentDescription = "添加自选")
                    }
                }
                if (showQuoteWarning) {
                    QuoteStatus("行情源暂时异常，显示的是最近价格", onDismissQuoteWarning)
                }
            }
        },
        snackbarHost = { SnackbarHost(snackbar) }
    ) { padding ->
        RefreshableList(
            isRefreshing = refreshing && instruments.isNotEmpty(),
            onRefresh = onRefresh,
            modifier = Modifier.fillMaxSize().padding(padding)
        ) {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                item("markets") { MarketSessions(markets) }
                if (!statusMessage.isNullOrBlank()) {
                    item("status") { QuoteStatus(statusMessage) }
                }
                if (instruments.isEmpty()) {
                    item("watchlist-state") {
                        if (refreshing) LoadingCards() else EmptyState("还没有自选股票", "添加自选", onSearch)
                    }
                }
                itemsIndexed(instruments, key = { _, instrument -> instrument.id }) { index, instrument ->
                    val remove = {
                        onRemove(instrument) {
                            snackbar.currentSnackbarData?.dismiss()
                            scope.launch {
                                val result = snackbar.showSnackbar("已移出${instrument.displayName}", "撤销", duration = SnackbarDuration.Short)
                                if (result == SnackbarResult.ActionPerformed) onRestore(instrument, index)
                            }
                        }
                    }
                    SwipeWatchlistRow(
                        instrument = instrument,
                        quote = quotes[instrument.id],
                        session = markets.firstOrNull { it.market == instrument.market },
                        sparkline = sparklines[instrument.id],
                        newsLine = when (val summary = newsSummaries[instrument.id]) {
                            null -> if (newsUnavailable) "消息暂不可用" else null
                            else -> if (newsFromCache) "${summary.label} · 缓存" else summary.label
                        },
                        onClick = { onOpenStock(instrument.id) },
                        onRemove = remove,
                        modifier = Modifier.animateItem()
                    )
                }
            }
        }
    }
}

@Composable
private fun MarketSessions(markets: List<MarketSession>) {
    val colors = MaterialTheme.colorScheme
    val statuses = markets.associateBy { it.market }
    Surface(shape = RoundedCornerShape(16.dp), color = colors.surfaceContainer) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Market.entries.forEach { market ->
                    val status = statuses[market]?.status
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text(market.label, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                        Row(horizontalArrangement = Arrangement.spacedBy(5.dp), verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(7.dp).background(sessionColor(status), CircleShape))
                            Text(
                                sessionText(status),
                                color = colors.onSurfaceVariant,
                                style = MaterialTheme.typography.bodySmall,
                                maxLines = 1
                            )
                        }
                    }
                }
            }
            if (markets.any { it.estimated }) {
                Text(
                    "常规时段估算 · 未考虑节假日",
                    color = colors.onSurfaceVariant,
                    style = MaterialTheme.typography.labelSmall
                )
            }
        }
    }
}

@Composable
private fun QuoteStatus(message: String, onDismiss: (() -> Unit)? = null) {
    val colors = MaterialTheme.colorScheme
    Surface(color = colors.surfaceContainer, contentColor = colors.onSurfaceVariant, shape = RoundedCornerShape(16.dp)) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Icon(Icons.Default.Info, contentDescription = null, modifier = Modifier.size(16.dp))
            Text(message, Modifier.weight(1f), style = MaterialTheme.typography.labelMedium)
            if (onDismiss != null) {
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Default.Close, contentDescription = "关闭行情提示")
                }
            }
        }
    }
}

@Composable
private fun SwipeWatchlistRow(
    instrument: Instrument,
    quote: Quote?,
    session: MarketSession?,
    sparkline: QuoteSparkline?,
    newsLine: String?,
    onClick: () -> Unit,
    onRemove: () -> Unit,
    modifier: Modifier = Modifier
) {
    val colors = MaterialTheme.colorScheme
    val threshold = with(LocalDensity.current) { 76.dp.toPx() }
    val state = remember(threshold) {
        SwipeToDismissBoxState(
            initialValue = SwipeToDismissBoxValue.Settled,
            positionalThreshold = { threshold }
        )
    }
    SwipeToDismissBox(
        state = state,
        modifier = modifier.clip(RoundedCornerShape(16.dp)),
        enableDismissFromStartToEnd = false,
        onDismiss = { if (it == SwipeToDismissBoxValue.EndToStart) onRemove() },
        backgroundContent = {
            if (state.dismissDirection == SwipeToDismissBoxValue.EndToStart) {
                Box(
                    Modifier.fillMaxSize().background(colors.errorContainer).padding(end = 24.dp),
                    contentAlignment = Alignment.CenterEnd
                ) {
                    Icon(Icons.Default.Delete, contentDescription = null, tint = colors.onErrorContainer)
                }
            }
        }
    ) {
        WatchlistQuoteRow(
            instrument,
            quote,
            onClick,
            Modifier.semantics {
                customActions = listOf(CustomAccessibilityAction("移出自选") {
                    onRemove()
                    true
                })
            },
            sparkline = sparkline,
            newsLine = newsLine,
            session = session,
        )
    }
}

@Composable
private fun WatchlistQuoteRow(
    instrument: Instrument,
    quote: Quote?,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    sparkline: QuoteSparkline? = null,
    newsLine: String? = "近 24 小时无重要消息",
    session: MarketSession? = null,
) {
    val colors = MaterialTheme.colorScheme
    val now = LocalQuoteNow.current
    val timeLine = quote.timeLine(now, session)
    val chart = sparkline?.forDisplay(instrument.market, now, session)
    Surface(
        onClick = onClick,
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        color = colors.surfaceContainerLow
    ) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        instrument.displayName,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.titleMedium,
                    )
                    MarketCode(instrument.symbol.takeUnless { it == instrument.displayName }, instrument.market)
                }
                val change = quote?.changePct
                WatchlistSparkline(chart?.line)
                Column(
                    modifier = Modifier.widthIn(min = 72.dp * LocalDensity.current.fontScale),
                    horizontalAlignment = Alignment.End,
                ) {
                    FlashingPrice(quote?.last, instrument.currency, timeLine.stale)
                    ChangePill(change)
                }
            }
            val timing = chart?.previousDate?.let { "走势 $it · ${timeLine.text}" } ?: timeLine.text
            Text(timing, Modifier.align(Alignment.End), color = colors.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall.copy(fontFeatureSettings = "tnum"))
            if (newsLine == null) {
                LoadingBlock(Modifier.fillMaxWidth(0.5f).height(16.dp))
            } else {
                Text(newsLine, color = colors.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

@Composable
private fun WatchlistSparkline(line: QuoteSparkline?) {
    val color = changeColor(line?.prevClose?.let { prior -> line.points.lastOrNull()?.minus(prior) })
    Canvas(Modifier.size(width = 64.dp, height = 24.dp).padding(2.dp)) {
        val points = line?.points ?: return@Canvas
        if (points.isEmpty()) return@Canvas
        if (points.size == 1) {
            drawCircle(color, 1.5.dp.toPx(), center)
            return@Canvas
        }
        val low = points.min()
        val high = points.max()
        val range = high - low
        val path = Path()
        points.forEachIndexed { index, price ->
            val x = size.width * index / points.lastIndex
            val y = if (range == 0.0) size.height / 2 else size.height * ((high - price) / range).toFloat()
            if (index == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        drawPath(path, color, style = Stroke(1.5.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
    }
}

@Composable
private fun FlashingPrice(price: Double?, currency: Currency, stale: Boolean) {
    val colors = LocalMarketColors.current
    val pulse = remember { Animatable(0f) }
    var previous by remember { mutableStateOf(price) }
    var direction by remember { mutableIntStateOf(0) }
    LaunchedEffect(price) {
        val old = previous
        previous = price
        if (old != null && price != null && price != old) {
            direction = price.compareTo(old)
            pulse.snapTo(0.75f)
            pulse.animateTo(0f, tween(720))
        } else {
            pulse.snapTo(0f)
        }
    }
    val flash = if (direction > 0) colors.upContainer else colors.downContainer
    Box(Modifier.background(flash.copy(alpha = if (stale) 0f else pulse.value), RoundedCornerShape(6.dp)).padding(horizontal = 4.dp, vertical = 3.dp)) {
        AnimatedContent(
            targetState = price,
            transitionSpec = { fadeIn(tween(150)) togetherWith fadeOut(tween(110)) },
            contentAlignment = Alignment.CenterEnd,
            label = "quotePrice"
        ) { shown ->
            Text(
                priceText(shown, currency),
                color = if (stale) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.titleMedium.copy(fontFeatureSettings = "tnum"),
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                softWrap = false,
            )
        }
    }
}

@Preview(name = "自选行情 · 浅色", widthDp = 390, showBackground = true)
@Preview(name = "自选行情 · 深色", widthDp = 390, showBackground = true, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun WatchlistRowPreview() {
    StockNewsTheme(dynamicColor = false) {
        Surface {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MarketSessions(listOf(MarketSession(Market.A, SessionStatus.OPEN, "Asia/Shanghai"), MarketSession(Market.US, SessionStatus.PRE, "America/New_York")))
                WatchlistQuoteRow(
                    Instrument("600519.SH", Market.A, "SSE", "600519", Currency.CNY, true, nameZh = "贵州茅台"),
                    Quote("600519.SH", Currency.CNY, "2026-11-24T06:45:00Z", 8, last = 1492.45, changePct = 1.85),
                    {}
                )
                WatchlistQuoteRow(
                    Instrument("NVDA.US", Market.US, "NASDAQ", "NVDA", Currency.USD, true, nameZh = "英伟达"),
                    Quote("NVDA.US", Currency.USD, "2026-11-24T06:45:00Z", 900, last = 177.36, changePct = -1.24),
                    {}
                )
            }
        }
    }
}
