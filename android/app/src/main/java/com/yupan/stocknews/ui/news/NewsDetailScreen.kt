package com.yupan.stocknews.ui.news

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconToggleButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.net.toUri
import com.yupan.stocknews.data.CnAccess
import com.yupan.stocknews.data.NewsInstrumentRef
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.RelatedSource
import com.yupan.stocknews.data.ScoreBreakdown
import com.yupan.stocknews.data.newsDisplayName
import com.yupan.stocknews.data.symbol
import com.yupan.stocknews.ui.LoadingBlock
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.attempt
import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.formatLocalDateTime
import com.yupan.stocknews.ui.market.ChangePill
import com.yupan.stocknews.ui.market.MarketCode
import com.yupan.stocknews.ui.market.PriceChart
import com.yupan.stocknews.ui.market.QuoteMetadata
import com.yupan.stocknews.ui.market.changeColor
import com.yupan.stocknews.ui.market.priceText
import com.yupan.stocknews.ui.parseTimestamp
import kotlin.math.roundToInt
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NewsDetailScreen(
    state: NewsDetailUiState,
    onBack: () -> Unit,
    onRefresh: () -> Unit,
    onOpenInstrument: (String) -> Unit,
    shareText: suspend (NewsItem) -> String,
    modifier: Modifier = Modifier,
    bookmarked: Boolean? = null,
    onBookmarkChange: (NewsItem, Boolean) -> Unit = { _, _ -> },
) {
    val context = LocalContext.current
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    val item = state.item
    fun openSource(link: Uri) {
        val intent = Intent(Intent.ACTION_VIEW, link).addCategory(Intent.CATEGORY_BROWSABLE)
        runCatching { context.startActivity(intent) }.onFailure {
            scope.launch { snackbar.showSnackbar("无法打开原文链接") }
        }
    }

    Scaffold(
        modifier = modifier,
        topBar = {
            Column {
                TopAppBar(
                    title = { Text("新闻详情", style = MaterialTheme.typography.titleMedium) },
                    navigationIcon = {
                        IconButton(onClick = onBack) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                        }
                    },
                    actions = {
                        if (item != null) {
                            if (bookmarked != null) {
                                IconToggleButton(
                                    checked = bookmarked,
                                    onCheckedChange = { onBookmarkChange(item, it) },
                                ) {
                                    NewsGlyph(
                                        if (bookmarked) NewsSymbol.Bookmarked else NewsSymbol.Bookmark,
                                        Modifier.size(24.dp),
                                        description = if (bookmarked) "取消收藏" else "收藏新闻",
                                    )
                                }
                            }
                            IconButton(onClick = {
                                scope.launch {
                                    attempt {
                                        val text = shareText(item)
                                        val send = Intent(Intent.ACTION_SEND).setType("text/plain")
                                            .putExtra(Intent.EXTRA_TEXT, text)
                                        context.startActivity(Intent.createChooser(send, "分享新闻"))
                                    }.onFailure { snackbar.showSnackbar("暂时无法分享新闻") }
                                }
                            }) {
                                NewsGlyph(NewsSymbol.Share, Modifier.size(24.dp), description = "分享新闻")
                            }
                        }
                    },
                )
                if (item != null && state.error != null) {
                    Text(
                        state.error,
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            }
        },
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        if (item == null) {
            Box(Modifier.fillMaxSize().padding(padding), contentAlignment = Alignment.Center) {
                if (state.loading) {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
                    ) { item { LoadingCards() } }
                } else {
                    NewsMessage(
                        icon = NewsSymbol.Offline,
                        title = "暂时无法加载新闻",
                        description = state.error ?: "这条消息暂时无法打开，请稍后再试。",
                        action = "重试",
                        onAction = onRefresh,
                    )
                }
            }
        } else {
            val instruments = remember(item.instruments) { item.instruments.distinctBy { it.instrumentId } }
            var showOriginal by rememberSaveable(item.id) { mutableStateOf(false) }
            var showScores by rememberSaveable(item.id) { mutableStateOf(false) }
            var showSources by rememberSaveable(item.id) { mutableStateOf(false) }
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(padding),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 24.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                item("headline") { NewsHeadline(item) }
                item("explanation") {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (item.unverified || item.resolution != null) RumorNotice(item)
                        NewsExplanation(item)
                    }
                }
                item.cnAccess?.takeIf { it.showInDetails }?.let { access ->
                    item("cn-access") { MainlandAccess(access, onOpenInstrument) }
                }
                item.originalTitleForDisclosure?.let { original ->
                    item("original-title") {
                        NewsDisclosure("查看原文标题", showOriginal, { showOriginal = !showOriginal }) {
                            Text(
                                original,
                                modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 16.dp),
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                item.scoreBreakdown?.let { breakdown ->
                    item("breakdown") { ScoreSection(breakdown, showScores) { showScores = !showScores } }
                }
                if (item.relatedSources.isNotEmpty()) {
                    item("related-sources") {
                        RelatedSources(item.relatedSources, showSources, { showSources = !showSources }, ::openSource)
                    }
                }
                if (instruments.isNotEmpty()) {
                    item("instruments-title") { SectionHeading("相关股票") }
                    items(instruments, key = { "instrument:${it.instrumentId}" }) { reference ->
                        val id = reference.instrumentId
                        RelatedQuoteCard(
                            reference,
                            state.instrumentNames[id],
                            state.quotes[id],
                            state.histories[id],
                            state.loading,
                            onClick = { onOpenInstrument(id) },
                        )
                    }
                }
                item("source") {
                    val link = remember(item.sourceUrl) { sourceLink(item.sourceUrl) }
                    if (link != null) {
                        Button(
                            onClick = { openSource(link) },
                            modifier = Modifier.fillMaxWidth(),
                            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
                        ) {
                            Text("查看原文")
                            Spacer(Modifier.width(7.dp))
                            NewsGlyph(NewsSymbol.External, Modifier.size(17.dp))
                        }
                    } else {
                        Text("暂无原文链接", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                item("disclaimer") {
                    NewsDisclaimer(text = "影响分用于新闻排序。方向是基于公开信息的解读，仅供参考，不构成投资建议。")
                }
            }
        }
    }
}

private fun sourceLink(url: String?) = url?.toUri()?.normalizeScheme()
    ?.takeIf { (it.scheme == "https" || it.scheme == "http") && !it.host.isNullOrBlank() }

@Composable
private fun MainlandAccess(access: CnAccess, onOpenInstrument: (String) -> Unit) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionHeading("境内怎么买")
        Text(access.note, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        val proxies = access.proxies.filter {
            it.instrumentId.isNotBlank() && it.symbol.isNotBlank() && it.nameZh.isNotBlank()
        }.distinctBy { it.instrumentId }.take(2)
        if (proxies.isNotEmpty()) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                proxies.forEach { proxy ->
                    AssistChip(
                        onClick = { onOpenInstrument(proxy.instrumentId) },
                        label = { Text("${proxy.nameZh} ${proxy.symbol}") },
                    )
                }
            }
        }
    }
}

@Composable
private fun NewsDisclosure(
    title: String,
    expanded: Boolean,
    onToggle: () -> Unit,
    content: @Composable () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Surface(shape = RoundedCornerShape(16.dp), color = colors.surfaceContainerLow) {
        Column(Modifier.fillMaxWidth()) {
            ListItem(
                modifier = Modifier.clickable(role = Role.Button, onClick = onToggle)
                    .semantics { stateDescription = if (expanded) "已展开" else "已收起" },
                trailingContent = {
                    Icon(if (expanded) Icons.Filled.KeyboardArrowUp else Icons.Filled.KeyboardArrowDown, null)
                },
                colors = ListItemDefaults.colors(containerColor = colors.surfaceContainerLow),
            ) { Text(title) }
            if (expanded) content()
        }
    }
}

@Composable
private fun RelatedSources(
    sources: List<RelatedSource>,
    expanded: Boolean,
    onToggle: () -> Unit,
    onOpenSource: (Uri) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val listColors = ListItemDefaults.colors(containerColor = colors.surfaceContainerLow)
    NewsDisclosure("另有 ${sources.size} 家来源报道", expanded, onToggle) {
        sources.forEach { source ->
            val link = remember(source.sourceUrl) { sourceLink(source.sourceUrl) }
            ListItem(
                modifier = if (link == null) Modifier else Modifier.clickable(
                    onClickLabel = "打开来源报道",
                    onClick = { onOpenSource(link) },
                ),
                supportingContent = { Text(formatLocalDateTime(source.publishedAt)) },
                trailingContent = if (link == null) null else {
                    { NewsGlyph(NewsSymbol.External, Modifier.size(18.dp), colors.onSurfaceVariant) }
                },
                colors = listColors,
            ) { Text(mediaSourceName(source.sourceName, source.sourceType)) }
        }
    }
}

@Composable
private fun NewsHeadline(item: NewsItem) {
    var explainImpact by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val headline = headlineText(item.title, item.summary)
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SignalPill(item.signal)
            ImpactBadge(item.impactScore)
            IconButton(onClick = { explainImpact = true }, modifier = Modifier.size(48.dp)) {
                NewsGlyph(NewsSymbol.Help, Modifier.size(20.dp), colors.onSurfaceVariant, description = "了解影响分")
            }
        }
        item.trackRecord?.let { record ->
            record.hitPercent?.let { percent ->
                Text(
                    "同类信号过去次日命中 $percent%（${record.samples} 次）",
                    style = MaterialTheme.typography.bodySmall,
                    color = colors.onSurfaceVariant,
                )
            }
        }
        Text(
            headline.title,
            modifier = Modifier.semantics { heading() },
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        headline.summary?.takeUnless { it == headline.title || it == item.reason }?.let {
            Text(it, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant)
        }
        val published = formatLocalDateTime(item.publishedAt)
        val author = item.author?.takeIf { it.isNotBlank() }
        val scopeLabel = "宏观资讯".takeIf { item.eventType == "macro" && item.instruments.isEmpty() }
        Text(
            listOfNotNull(scopeLabel, item.displaySourceName, author, published).joinToString(" · "),
            style = MaterialTheme.typography.bodySmall.copy(fontFeatureSettings = "tnum"),
            color = colors.onSurfaceVariant,
        )
    }

    if (explainImpact) {
        AlertDialog(
            onDismissRequest = { explainImpact = false },
            title = { Text("影响分是什么？") },
            text = { Text("影响分越高，表示这条消息可能对相关股票价格影响越大。分数由算法估计，不能保证准确。") },
            confirmButton = { TextButton(onClick = { explainImpact = false }) { Text("知道了") } },
        )
    }
}

@Composable
private fun RumorNotice(item: NewsItem) {
    val colors = MaterialTheme.colorScheme
    val resolution = item.resolution
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = if (resolution == null) colors.tertiaryContainer else colors.surfaceContainer,
        contentColor = if (resolution == null) colors.onTertiaryContainer else colors.onSurfaceVariant,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.Top,
        ) {
            NewsGlyph(if (resolution == null) NewsSymbol.Warning else NewsSymbol.Info, Modifier.size(20.dp))
            val message = if (resolution == null) {
                "消息尚未证实，可信度 ${item.credibilityLabel}。须有同一发行人的公告原文（交易所、巨潮资讯 cninfo、" +
                    "港交所 HKEX 或公司投资者关系网站）明确支持或否认同一说法。问询函、转载或媒体报道均不足以定案。"
            } else {
                val updated = item.rumorStatusAt?.let(::parseTimestamp)?.let(::formatLocalClock)
                listOfNotNull(updated, resolution.label).joinToString(" ") + "。可信度 ${item.credibilityLabel}。"
            }
            Text(
                message,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
            )
        }
    }
}

@Composable
private fun NewsExplanation(item: NewsItem) {
    val colors = MaterialTheme.colorScheme
    Surface(shape = RoundedCornerShape(16.dp), color = colors.surfaceContainerLow) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            SectionHeading("为什么")
            Text(item.reason, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            item.analysis?.takeIf { it.isNotBlank() && it != item.reason }?.let {
                Text(it, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun ScoreSection(breakdown: ScoreBreakdown, expanded: Boolean, onToggle: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    NewsDisclosure("评分细节", expanded, onToggle) {
        val measures = listOf(
            "情绪强度" to breakdown.sentimentStrength,
            "新鲜度" to breakdown.novelty,
            "来源可信度" to breakdown.sourceCred,
            "市场反应" to breakdown.reaction,
            "时效" to breakdown.recency,
        )
        Column(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            measures.forEach { (name, score) ->
                val fraction = score?.coerceIn(0.0, 1.0)
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(name, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant)
                        Text(
                            fraction?.let { "${(it * 100).roundToInt()} / 100" } ?: "暂无",
                            style = MaterialTheme.typography.labelMedium.copy(fontFeatureSettings = "tnum"),
                            color = if (fraction == null) colors.onSurfaceVariant else colors.primary,
                        )
                    }
                    ProgressTrack(
                        fraction?.toFloat() ?: 0f,
                        colors.primary,
                        colors.surfaceContainer,
                        Modifier.fillMaxWidth().height(5.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun SectionHeading(text: String) {
    Text(
        text,
        modifier = Modifier.semantics { heading() },
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.SemiBold,
    )
}

@Composable
private fun RelatedQuoteCard(
    reference: NewsInstrumentRef,
    resolvedName: String?,
    quote: Quote?,
    history: PriceHistory?,
    loading: Boolean,
    onClick: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val symbol = reference.symbol
    val name = reference.newsDisplayName(resolvedName)
    val change = quote?.changePct ?: reference.changePct
    val chartDirection = change ?: history?.prevClose?.let { prior -> history.points.lastOrNull()?.p?.minus(prior) }

    Surface(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().animateContentSize(),
        shape = RoundedCornerShape(16.dp),
        color = colors.surfaceContainerLow,
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    Text(name, style = MaterialTheme.typography.titleMedium)
                    if (reference.market != null) {
                        MarketCode(symbol.takeUnless { it == name }, reference.market)
                    } else if (symbol != name) {
                        Text(symbol, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
                    }
                    reference.signal?.let { signal -> SignalPill(signal, label = "消息 · ${signal.label}") }
                }
                Column(horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    AnimatedContent(
                        targetState = priceText(quote?.last, quote?.currency),
                        transitionSpec = { fadeIn() togetherWith fadeOut() },
                        label = "相关股价",
                    ) { price ->
                        Text(price, style = MaterialTheme.typography.titleMedium.copy(fontFeatureSettings = "tnum"))
                    }
                    ChangePill(change)
                }
            }
            if (history != null) {
                val data = if (history.prevClose == null && quote?.prevClose != null) history.copy(prevClose = quote.prevClose) else history
                PriceChart(data, changeColor(chartDirection), Modifier.fillMaxWidth().height(50.dp), interactive = false)
            } else if (loading) {
                LoadingBlock(Modifier.fillMaxWidth().height(48.dp))
            } else {
                Text(
                    "暂无分时走势",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }
            quote?.let {
                QuoteMetadata(it, it.currency, MaterialTheme.typography.labelSmall)
            }
        }
    }
}
