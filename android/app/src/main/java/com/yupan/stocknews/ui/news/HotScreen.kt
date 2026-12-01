package com.yupan.stocknews.ui.news

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LargeFlexibleTopAppBar
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsPropertyReceiver
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.toggleableState
import androidx.compose.ui.state.ToggleableState
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketMood
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.LoadingBlock
import com.yupan.stocknews.ui.RefreshableList
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.ScrollToTopButton
import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.market.MarketOverview
import com.yupan.stocknews.ui.settings.EXTERNAL_NETWORK_HINT
import com.yupan.stocknews.ui.settings.HotConnectionStatus
import com.yupan.stocknews.ui.settings.SERVER_ADDRESS_EXAMPLE
import java.time.Instant
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

internal fun shouldRevealFirstMood(alreadyShown: Boolean, index: Int, offset: Int, scrolling: Boolean): Boolean =
    !alreadyShown && index == 0 && offset == 0 && !scrolling

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun HotScreen(
    state: HotUiState,
    onFiltersChange: (HotFilters) -> Unit,
    onRefresh: () -> Unit,
    onOpenNews: (String) -> Unit,
    onLoadMore: () -> Unit,
    modifier: Modifier = Modifier,
    onAcceptNew: () -> Unit = {},
    mood: MarketMood? = null,
    watchlistSyncError: String? = null,
    markets: List<MarketSession> = emptyList(),
    indexQuotes: Map<Market, Quote> = emptyMap(),
    onShowSignalGuide: () -> Unit = {},
    connectionStatus: HotConnectionStatus = HotConnectionStatus.Ready,
    reconnecting: Boolean = false,
    onReconnect: () -> Unit = {},
    onUseDemo: () -> Unit = {},
    onConfigureServer: () -> Unit = {},
) {
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    val titleScale = LocalDensity.current.fontScale.coerceAtLeast(1f)
    val collapsedHeight = 46.dp + 42.dp * (titleScale - 1f)
    val expandedHeight = collapsedHeight + 40.dp + 34.dp * (titleScale - 1f)
    val horizontalInsets = WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal)
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val setupRequired = connectionStatus == HotConnectionStatus.SetupRequired
    val offline = connectionStatus == HotConnectionStatus.Offline
    val offerDemo = connectionStatus == HotConnectionStatus.DemoAvailable
    val waitingForServer = connectionStatus == HotConnectionStatus.Connecting
    val connecting = waitingForServer || offline && reconnecting
    val awaitingServer = waitingForServer || offerDemo || setupRequired
    val noFeed = state.items.isEmpty()
    var moodShown by rememberSaveable { mutableStateOf(false) }
    if (mood != null && !moodShown) {
        // Check the existing anchor before the newly inserted card is measured.
        SideEffect {
            if (shouldRevealFirstMood(moodShown, listState.firstVisibleItemIndex,
                    listState.firstVisibleItemScrollOffset, listState.isScrollInProgress) && scroll.state.heightOffset == 0f
            ) {
                listState.requestScrollToItem(0)
            }
            moodShown = true
        }
    }
    if (state.items.isEmpty() && state.nextCursor != null) {
        LaunchedEffect(state.nextCursor) {
            if (state.error == null) onLoadMore()
        }
    }
    val expandAppBar = {
        scroll.state.heightOffset = 0f
        scroll.state.contentOffset = 0f
    }
    val applyFilters: (HotFilters) -> Unit = { filters ->
        if (filters != state.filters) {
            onFiltersChange(filters)
            scope.launch {
                listState.scrollToItem(0)
                expandAppBar()
            }
        }
    }

    Scaffold(
        modifier = modifier.nestedScroll(scroll.nestedScrollConnection),
        contentWindowInsets = horizontalInsets,
        topBar = {
            Column {
                LargeFlexibleTopAppBar(
                    title = { Text("热点", style = MaterialTheme.typography.titleMedium, maxLines = 1) },
                    subtitle = {
                        if (setupRequired) {
                            Text("未配置服务器", style = MaterialTheme.typography.labelMedium)
                        } else {
                            HotStatus(state, connecting, offline, offerDemo)
                        }
                    },
                    collapsedHeight = collapsedHeight,
                    expandedHeight = expandedHeight,
                    scrollBehavior = scroll,
                    actions = {
                        if (state.source == HotSource.Cache && !noFeed) {
                            TextButton(onClick = onRefresh) { Text("重试") }
                        }
                        ScrollToTopButton(listState, onReachedTop = expandAppBar)
                        HotHelpMenu(onShowSignalGuide)
                    },
                    colors = TopAppBarDefaults.topAppBarColors(
                        scrolledContainerColor = MaterialTheme.colorScheme.surface,
                    ),
                )
                if (!awaitingServer) {
                    MarketOverview(
                        markets,
                        indexQuotes,
                        Modifier.fillMaxWidth().windowInsetsPadding(horizontalInsets)
                            .padding(horizontal = 16.dp, vertical = 4.dp),
                    )
                    HotFilterRow(state.filters, applyFilters, Modifier.windowInsetsPadding(horizontalInsets))
                }
            }
        },
    ) { padding ->
        RefreshableList(
            isRefreshing = state.refreshing && state.source != HotSource.Loading,
            onRefresh = onRefresh,
            modifier = Modifier.fillMaxSize().padding(padding),
        ) {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (!setupRequired && state.filters.watchlistOnly && watchlistSyncError != null) {
                    item("watchlist-sync-error") {
                        Text(watchlistSyncError, color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall)
                    }
                }
                if (mood != null) {
                    item("market-mood") { MarketMoodCard(mood, onOpenNews) }
                }
                when {
                    setupRequired -> {
                        item("configure-server") {
                            Column(
                                modifier = Modifier.fillParentMaxHeight(0.82f).fillMaxWidth(),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.Center,
                            ) {
                                NewsMessage(
                                    icon = NewsSymbol.Offline,
                                    title = "连接自建服务器",
                                    description = "在「我的」填写后端地址（例如 $SERVER_ADDRESS_EXAMPLE 或 Tailscale 地址）和可选的访问令牌。",
                                    action = "配置服务器",
                                    onAction = onConfigureServer,
                                )
                                TextButton(onClick = onUseDemo) { Text("用演示数据看看") }
                            }
                        }
                    }
                    waitingForServer || connecting && noFeed -> {
                        item("connecting") { LoadingCards() }
                    }
                    offerDemo || offline && noFeed -> {
                        item("connection-failed") {
                            Column(
                                modifier = Modifier.fillParentMaxHeight(0.82f).fillMaxWidth(),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.Center,
                            ) {
                                NewsMessage(
                                    icon = NewsSymbol.Offline,
                                    title = if (offerDemo) "未连接到服务器" else "服务器暂不可用",
                                    description = if (offerDemo) {
                                        "$EXTERNAL_NETWORK_HINT。可在「我的」检查服务器地址与访问令牌。"
                                    } else {
                                        EXTERNAL_NETWORK_HINT
                                    },
                                    action = "重新连接",
                                    onAction = onReconnect,
                                )
                                if (offerDemo) TextButton(onClick = onUseDemo) { Text("用演示数据看看") }
                            }
                        }
                    }
                    state.items.isNotEmpty() -> {
                        items(state.items, key = { "news:${it.id}" }) { news ->
                            HotNewsCard(
                                news,
                                onClick = { onOpenNews(news.id) },
                                modifier = Modifier.animateItem(),
                                instrumentNames = state.instrumentNames,
                                emphasizeResolution = state.filters.onlyRumors,
                            )
                        }
                        if (state.nextCursor != null) {
                            item("next-page") {
                                LaunchedEffect(state.nextCursor) {
                                    if (state.error == null) onLoadMore()
                                }
                                Box(Modifier.fillMaxWidth().height(48.dp), contentAlignment = Alignment.Center) {
                                    if (state.loadingMore) {
                                        LoadingBlock(Modifier.width(96.dp).height(12.dp))
                                    } else {
                                        TextButton(onClick = onLoadMore) {
                                            Text(state.error?.let { "$it · 重试" } ?: "加载更多")
                                        }
                                    }
                                }
                            }
                        } else {
                            item("disclaimer") {
                                NewsDisclaimer(Modifier.padding(vertical = 8.dp))
                            }
                        }
                    }
                    state.source == HotSource.Loading || state.loadingMore ||
                        (state.nextCursor != null && state.error == null) -> item("loading") { LoadingCards() }
                    state.source == HotSource.Unavailable || state.source == HotSource.Cache || state.error != null -> {
                        item("unavailable") {
                            NewsMessage(
                                icon = NewsSymbol.Offline,
                                title = "暂时无法加载热点",
                                description = state.error ?: "当前没有可显示的热点缓存，请检查网络后再试。",
                                action = "重试",
                                onAction = if (state.nextCursor != null) onLoadMore else onRefresh,
                                modifier = Modifier.fillParentMaxHeight(0.82f),
                            )
                        }
                    }
                    else -> item("empty") {
                        val hasFilters = state.filters.copy(sort = NewsSort.Impact) != HotFilters()
                        EmptyState(
                            message = if (state.filters.watchlistOnly) "近 24 小时暂无自选相关消息" else "暂无符合条件的热点",
                            action = if (hasFilters) "清除筛选" else "刷新",
                            onAction = if (hasFilters) {
                                { applyFilters(HotFilters(sort = state.filters.sort)) }
                            } else {
                                onRefresh
                            },
                            modifier = if (state.source == HotSource.Live) Modifier.fillParentMaxHeight(0.82f) else Modifier,
                        )
                    }
                }
            }
            val pending = state.pendingCount
            if (pending > 0 && !awaitingServer && !state.refreshing) {
                FilledTonalButton(
                    onClick = {
                        onAcceptNew()
                        listState.requestScrollToItem(0)
                        expandAppBar()
                    },
                    modifier = Modifier.align(Alignment.TopCenter).padding(top = 4.dp),
                    shape = RoundedCornerShape(8.dp),
                ) { Text("${pending} 条新消息") }
            }
        }
    }
}

@Composable
private fun HotHelpMenu(onShowSignalGuide: () -> Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    Box {
        IconButton(onClick = { expanded = true }) {
            Icon(Icons.Filled.MoreVert, contentDescription = "更多选项")
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            DropdownMenuItem(
                text = { Text("怎么看信号") },
                leadingIcon = { NewsGlyph(NewsSymbol.Help, Modifier.size(24.dp)) },
                onClick = {
                    expanded = false
                    onShowSignalGuide()
                },
            )
        }
    }
}

@Composable
private fun HotStatus(state: HotUiState, connecting: Boolean, offline: Boolean, offerDemo: Boolean) {
    val colors = MaterialTheme.colorScheme
    val updatedAt = state.updatedAt
    val manualUpdate = state.manualUpdateAt
    var showConfirmation by remember(manualUpdate) { mutableStateOf(false) }
    LaunchedEffect(manualUpdate) {
        val remaining = (manualUpdate ?: return@LaunchedEffect).plusSeconds(3).toEpochMilli() - Instant.now().toEpochMilli()
        if (remaining > 0) {
            showConfirmation = true
            delay(remaining)
            showConfirmation = false
        }
    }
    val (status, statusColor) = when {
        updatedAt != null && (offline || state.source == HotSource.Cache) ->
            "离线 · 显示 ${formatLocalClock(updatedAt)} 的缓存" to colors.tertiary
        connecting -> "正在连接服务器…" to colors.primary
        offline || offerDemo -> "服务器暂不可用" to colors.error
        showConfirmation && manualUpdate != null -> "已更新 ${formatLocalClock(manualUpdate)}" to colors.primary
        else -> when (state.source) {
            HotSource.Loading -> {
                LoadingBlock(Modifier.width(96.dp).height(12.dp))
                return
            }
            HotSource.Live -> (updatedAt?.let { "更新于 ${formatLocalClock(it)}" } ?: "已连接服务器") to colors.primary
            HotSource.Demo -> "示例行情与新闻" to colors.primary
            HotSource.Cache -> "当前离线" to colors.tertiary
            HotSource.Unavailable -> "服务器暂不可用" to colors.error
        }
    }

    Row(horizontalArrangement = Arrangement.spacedBy(7.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(6.dp).background(statusColor, CircleShape))
        Text(
            text = status,
            style = MaterialTheme.typography.labelMedium,
            color = colors.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun HotFilterRow(filters: HotFilters, onChange: (HotFilters) -> Unit, modifier: Modifier = Modifier) {
    var menuOpen by remember { mutableStateOf(false) }
    val options = listOf(null) + Market.entries
    val hasOptions = filters.watchlistOnly || !filters.includeRumors || filters.onlyRumors || filters.sort != NewsSort.Impact
    val colors = MaterialTheme.colorScheme
    val chipColors = FilterChipDefaults.filterChipColors(
        selectedContainerColor = colors.secondaryContainer,
        selectedLabelColor = colors.onSecondaryContainer,
    )

    Surface(modifier = modifier, color = MaterialTheme.colorScheme.surface) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            FlowRow(
                modifier = Modifier.weight(1f),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                options.forEach { market ->
                    FilterChip(
                        selected = filters.market == market,
                        onClick = { onChange(filters.copy(market = market)) },
                        label = { Text(market?.label ?: "全部", maxLines = 1) },
                        colors = chipColors,
                    )
                }
            }
            Box {
                val icon: @Composable () -> Unit = {
                    NewsGlyph(NewsSymbol.Tune, Modifier.size(22.dp), description = "筛选与排序")
                }
                if (hasOptions) {
                    FilledTonalIconButton(onClick = { menuOpen = true }, content = icon)
                } else {
                    IconButton(onClick = { menuOpen = true }, content = icon)
                }
                DropdownMenu(
                    expanded = menuOpen,
                    onDismissRequest = { menuOpen = false },
                    modifier = Modifier.width(216.dp),
                ) {
                    HotFilterSwitchItem("与我相关", filters.watchlistOnly) {
                        onChange(filters.copy(watchlistOnly = !filters.watchlistOnly))
                        menuOpen = false
                    }
                    HotFilterSwitchItem("包含传闻", filters.includeRumors) {
                        onChange(filters.copy(includeRumors = !filters.includeRumors, onlyRumors = false))
                    }
                    HotFilterSwitchItem("仅看传闻", filters.onlyRumors) {
                        onChange(filters.copy(includeRumors = true, onlyRumors = !filters.onlyRumors))
                    }
                    HorizontalDivider(Modifier.padding(horizontal = 12.dp, vertical = 6.dp))
                    Text(
                        "排序",
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    NewsSort.entries.forEach { sort ->
                        val isSelected = filters.sort == sort
                        DropdownMenuItem(
                            text = { Text(if (sort == NewsSort.Impact) "影响优先" else "最新优先") },
                            modifier = Modifier.semantics { hotSortOption(isSelected) },
                            trailingIcon = { RadioButton(selected = isSelected, onClick = null) },
                            onClick = {
                                onChange(filters.copy(sort = sort))
                                menuOpen = false
                            },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun HotFilterSwitchItem(label: String, checked: Boolean, onClick: () -> Unit) {
    DropdownMenuItem(
        text = { Text(label) },
        modifier = Modifier.semantics { hotFilterSwitch(checked) },
        trailingIcon = { Switch(checked = checked, onCheckedChange = null) },
        onClick = onClick,
    )
}

internal fun SemanticsPropertyReceiver.hotFilterSwitch(checked: Boolean) {
    role = Role.Switch
    toggleableState = ToggleableState(checked)
}

internal fun SemanticsPropertyReceiver.hotSortOption(isSelected: Boolean) {
    role = Role.RadioButton
    selected = isSelected
}
