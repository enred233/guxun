package com.yupan.stocknews.ui

import android.app.Application
import android.os.Bundle
import android.os.SystemClock
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.viewModelScope
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.DataUnavailableException
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.NewsFeed
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.QuoteSparkline
import com.yupan.stocknews.data.SPARKLINE_BATCH_SIZE
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.StockNewsSummary
import com.yupan.stocknews.data.healthRejectionMessage
import com.yupan.stocknews.data.tokenlessRejectionMessage
import com.yupan.stocknews.data.StockRepository
import com.yupan.stocknews.data.ThemeMode
import com.yupan.stocknews.data.normalizedServerBase
import com.yupan.stocknews.data.summarizeStockNews
import com.yupan.stocknews.ui.news.HOT_CARD_INSTRUMENT_LIMIT
import com.yupan.stocknews.ui.news.HotFeed
import com.yupan.stocknews.ui.news.HotFilters
import com.yupan.stocknews.ui.news.HotQuery
import com.yupan.stocknews.ui.news.HotUiState
import com.yupan.stocknews.ui.news.MarketMoodFeed
import com.yupan.stocknews.ui.news.NewsSort
import com.yupan.stocknews.ui.settings.needsHotConnection
import com.yupan.stocknews.ui.settings.ConnectionUiState
import com.yupan.stocknews.ui.settings.EXTERNAL_NETWORK_HINT
import java.io.IOException
import java.time.Instant
import kotlin.time.Duration.Companion.minutes
import kotlin.time.TimeSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import retrofit2.HttpException

data class WatchlistUiState(
    val quotes: Map<String, Quote> = emptyMap(),
    val markets: List<MarketSession> = emptyList(),
    val indexQuotes: Map<Market, Quote> = emptyMap(),
    val refreshing: Boolean = false,
    val statusMessage: String? = null,
    val quoteSourceDegraded: Boolean = false,
    val quoteWarningDismissed: Boolean = false,
    val newsSummaries: Map<String, StockNewsSummary> = emptyMap(),
    val newsFromCache: Boolean = false,
    val newsUnavailable: Boolean = false,
    val syncError: String? = null,
)

internal fun WatchlistUiState.withSyncResult(result: Result<Unit>) = copy(
    syncError = result.exceptionOrNull()?.let { "自选同步失败 · ${connectionError(it, "请下拉重试。")}" },
)

class AppViewModel(application: Application, private val savedState: SavedStateHandle) : AndroidViewModel(application) {
    internal val repository = StockRepository(application)
    val settings = repository.settings.stateIn(viewModelScope, SharingStarted.Eagerly, AppSettings())
    val instruments = repository.watchlist.stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    val welcomeCompleted = repository.welcomeCompleted.stateIn<Boolean?>(viewModelScope, SharingStarted.Eagerly, null)

    private val filters = MutableStateFlow(restoreFilters())
    private val _hot = MutableStateFlow(HotUiState(filters = filters.value))
    val hot = _hot.asStateFlow()
    internal val marketMood = MarketMoodFeed()
    private val hotFeed = HotFeed(viewModelScope, _hot, ::getHot)
    private val _watch = MutableStateFlow(WatchlistUiState())
    val watch = _watch.asStateFlow()
    private val _sparklines = MutableStateFlow<Map<String, QuoteSparkline>>(emptyMap())
    val sparklines = _sparklines.asStateFlow()
    private val sparklineCache = mutableMapOf<String, CachedSparkline>()
    private val _connection = MutableStateFlow(ConnectionUiState())
    val connection = _connection.asStateFlow()
    private val _announcements = Channel<String>(Channel.BUFFERED)
    val announcements = _announcements.receiveAsFlow()
    private val initialConnectionComplete = MutableStateFlow(false)
    private val _foregroundRefresh = MutableStateFlow(0)
    internal val foregroundRefresh = _foregroundRefresh.asStateFlow()
    private val watchRefresh = MutableStateFlow(RefreshRequest())
    private val backendSettings = flow {
        initialConnectionComplete.first { it }
        emitAll(repository.settings.map(AppSettings::dataPreferences).distinctUntilChanged())
    }
    private val watchQueries = combine(backendSettings, repository.watchlist) { config, watchlist ->
        config to watchlist.map(Instrument::id)
    }.distinctUntilChanged()
    private var hotWatchlistOnlyChanged = false
    private var watchConfig: AppSettings? = null
    private var overviewConfig: AppSettings? = null
    private var lastWatchNews: WatchNewsRequest? = null

    init {
        viewModelScope.launch {
            repository.welcomeCompleted.first { it }
            requestConnection { resolveConnection() }
        }
        viewModelScope.launch {
            val savedSelection = repository.savedHotWatchlistOnly()
            if (savedSelection != null && !hotWatchlistOnlyChanged) {
                filters.update { it.copy(watchlistOnly = savedSelection) }
                _hot.update { it.copy(filters = filters.value) }
            }
            repository.welcomeCompleted.first { it }
            val endpoints = repository.settings.map(AppSettings::dataPreferences)
            val queries = combine(endpoints, filters, repository.watchlist) { config, filter, watchlist ->
                val ids = if (filter.watchlistOnly) watchlist.map(Instrument::id) else emptyList()
                HotQuery(config, filter, ids)
            }
            hotFeed.collect(queries)
        }
        viewModelScope.launch {
            combine(watchQueries, watchRefresh, ::Pair).collectLatest { (query, _) ->
                syncWatchlist(query.first)
            }
        }
        viewModelScope.launch {
            hot.map { it.updatedAt to it.items }.distinctUntilChanged().collectLatest { (_, items) ->
                val config = hotFeed.currentQuery?.settings ?: return@collectLatest
                val known = _hot.value.instrumentNames
                val references = items.asSequence().flatMap { it.instruments.take(HOT_CARD_INSTRUMENT_LIMIT) }
                    .filterNot { it.instrumentId in known }
                repository.resolveNewsInstrumentNames(config, references) { id, name ->
                    if (hotFeed.currentQuery?.settings == config) _hot.update {
                        it.copy(instrumentNames = it.instrumentNames + (id to name))
                    }
                }
            }
        }
    }

    suspend fun refreshInForeground(networkChanges: Flow<Unit>): Unit = coroutineScope {
        launch {
            networkChanges.collectLatest {
                refreshAfterConnectionChange()
                hotFeed.poll()
            }
        }
        launch {
            while (isActive) {
                delay(60_000)
                if (needsHotConnection() && !_connection.value.busy) {
                    refreshAfterConnectionChange()
                }
            }
        }
    }

    private suspend fun refreshAfterConnectionChange() {
        if (initialConnectionComplete.value) requestConnection { resolveConnection() }
        initialConnectionComplete.first { it }
        connection.first { !it.busy }
        refreshWatchAndDetails()
    }

    private fun refreshWatchAndDetails() {
        watchRefresh.update { RefreshRequest(it.sequence + 1, forceMarketOverview = true) }
        _foregroundRefresh.update { it + 1 }
    }

    fun changeHotFilters(value: HotFilters) {
        val previous = filters.value
        if (value == previous) return
        filters.value = value
        if (hotFeed.currentQuery == null) _hot.update { it.copy(filters = value) }
        savedState[HOT_FILTERS] = Bundle().apply {
            putString("market", value.market?.name)
            putBoolean("watchlistOnly", value.watchlistOnly)
            putBoolean("includeRumors", value.includeRumors)
            putBoolean("onlyRumors", value.onlyRumors)
            putString("sort", value.sort.name)
        }
        if (value.watchlistOnly != previous.watchlistOnly) {
            hotWatchlistOnlyChanged = true
            viewModelScope.launch { repository.saveHotWatchlistOnly(value.watchlistOnly) }
        }
    }

    private fun restoreFilters(): HotFilters {
        val stored = savedState.get<Bundle>(HOT_FILTERS) ?: return HotFilters()
        return HotFilters(
            market = Market.entries.find { it.name == stored.getString("market") },
            watchlistOnly = stored.getBoolean("watchlistOnly"),
            includeRumors = stored.getBoolean("includeRumors", true),
            onlyRumors = stored.getBoolean("onlyRumors"),
            sort = NewsSort.entries.find { it.name == stored.getString("sort") } ?: NewsSort.Impact,
        )
    }

    fun completeWelcome() {
        if (_connection.value.busy) return
        viewModelScope.launch { repository.completeWelcome() }
    }

    fun refreshHot() {
        hotFeed.refresh()
        if (needsHotConnection()) requestConnection { resolveConnection() }
        watchRefresh.update { RefreshRequest(it.sequence + 1, forceMarketOverview = true) }
    }

    private fun needsHotConnection() = _connection.value.needsHotConnection(settings.value, hot.value.source)

    fun refreshWatchlist() {
        watchRefresh.update { RefreshRequest(it.sequence + 1, showIndicator = true) }
    }

    fun dismissQuoteWarning() = _watch.update { it.copy(quoteWarningDismissed = it.quoteSourceDegraded) }

    fun pollHot() = hotFeed.poll()

    internal fun onLiveNewsDetail(config: AppSettings, item: NewsItem, detailVerdictChanged: Boolean) =
        hotFeed.onLiveDetail(config, item, detailVerdictChanged)

    fun acceptPendingHot() = hotFeed.acceptPendingHot()

    fun loadMoreHot() = hotFeed.loadMoreHot()

    private suspend fun getHot(query: HotQuery, cursor: String?): NewsFeed {
        if (query.filters.watchlistOnly && cursor == null) {
            syncWatchlist(query.settings)
        }
        return repository.news(
            query.settings,
            market = query.filters.market,
            watchlistOnly = query.filters.watchlistOnly,
            includeRumors = query.filters.includeRumors,
            onlyRumors = query.filters.onlyRumors,
            sort = query.filters.sort.wireValue,
            cursor = cursor,
            foregroundHot = true,
        )
    }

    suspend fun refreshMarketPage(watchlist: Boolean): Unit = coroutineScope {
        launch {
            combine(backendSettings, watchRefresh, ::Pair).collectLatest { (config, refresh) ->
                if (overviewConfig != config) {
                    overviewConfig = config
                    _watch.update { it.copy(markets = emptyList(), indexQuotes = emptyMap()) }
                }
                var force = refresh.showIndicator || refresh.forceMarketOverview
                while (isActive) {
                    attempt { repository.marketOverview(config, force) }.onSuccess { snapshot ->
                        _watch.update { it.copy(markets = snapshot.markets, indexQuotes = snapshot.indexQuotes) }
                    }
                    force = false
                    delay(60_000)
                }
            }
        }
        if (watchlist) {
            combine(watchQueries, watchRefresh, ::Pair).collectLatest { (query, refresh) ->
                val (config, ids) = query
                if (config != watchConfig) {
                    watchConfig = config
                    sparklineCache.clear()
                    _watch.update { WatchlistUiState(markets = it.markets, indexQuotes = it.indexQuotes, syncError = it.syncError) }
                }
                coroutineScope {
                    launch {
                        var force = refresh.showIndicator
                        while (isActive) {
                            loadSparklines(config, ids, force)
                            force = false
                            delay(60_000)
                        }
                    }
                    launch {
                        var force = refresh.showIndicator || refresh.forceMarketOverview
                        while (isActive) {
                            loadWatchNews(config, ids.toSet(), force)
                            force = false
                            delay(60_000)
                            syncWatchlist(config)
                        }
                    }
                    pollWatchQuotes(config, ids, refresh.showIndicator)
                }
            }
        }
    }

    private suspend fun pollWatchQuotes(config: AppSettings, ids: List<String>, showIndicator: Boolean) {
        _watch.update { it.copy(refreshing = showIndicator || (ids.isNotEmpty() && it.quotes.isEmpty())) }
        val lastAttempt = mutableMapOf<String, Long>()
        while (true) {
            val started = SystemClock.elapsedRealtime()
            val now = Instant.now()
            val due = _watch.value.dueQuoteIds(ids, lastAttempt, started, now)
            if (due.isNotEmpty() || ids.isEmpty()) {
                // /v1/quotes accepts at most 100 instruments per request.
                val results = coroutineScope {
                    due.chunked(100).map { batch -> async { attempt { repository.quotes(config, batch) } } }.awaitAll()
                }
                val snapshots = results.mapNotNull { it.getOrNull() }
                due.forEach { lastAttempt[it] = started }
                _watch.update { previous ->
                    previous.withQuoteBatch(ids, due, snapshots.flatMap { it.items }, Instant.now()).copy(
                        refreshing = false,
                        statusMessage = when {
                            config.demoMode -> "演示数据"
                            results.any { it.isFailure } -> "暂时无法更新报价 · 下拉重试"
                            snapshots.any { it.source == DataSource.TENCENT } -> "服务器暂不可用 · 腾讯行情"
                            else -> null
                        },
                    )
                }
            } else {
                _watch.update { it.withQuoteAvailability(ids.size, now) }
            }
            if (ids.isEmpty() || config.demoMode) return
            // Request starts set the cadence. Slow responses never overlap the next batch.
            delay((started + OPEN_QUOTE_INTERVAL_MS - SystemClock.elapsedRealtime()).coerceAtLeast(1))
        }
    }

    private suspend fun syncWatchlist(config: AppSettings) {
        val result = attempt { repository.syncWatchlist(config) }
        _watch.update { it.withSyncResult(result) }
    }

    private suspend fun loadWatchNews(config: AppSettings, ids: Set<String>, force: Boolean) {
        val previous = lastWatchNews
        if (!force && previous != null && previous.settings == config && previous.ids == ids &&
            previous.finished.elapsedNow() < 1.minutes
        ) return
        _watch.update { it.copy(newsUnavailable = false) }
        val result = attempt { repository.stockNews(config, followedIds = ids) }.getOrNull()
        lastWatchNews = WatchNewsRequest(config, ids, TimeSource.Monotonic.markNow())
        val summaries = if (result == null) emptyMap() else ids.associateWith { id ->
            summarizeStockNews(result.items, id)
        }
        _watch.update {
            it.copy(
                newsSummaries = summaries,
                newsFromCache = result?.source == DataSource.CACHE,
                newsUnavailable = result == null,
            )
        }
    }

    private suspend fun loadSparklines(config: AppSettings, ids: List<String>, force: Boolean) {
        sparklineCache.keys.retainAll(ids.toSet())
        fun publish() {
            _sparklines.value = sparklineCache.mapNotNull { (id, cached) -> cached.line?.let { id to it } }.toMap()
        }
        publish()
        ids.filter { id ->
            val entry = sparklineCache[id]
            force || entry == null || entry.isDue(SystemClock.elapsedRealtime())
        }.chunked(SPARKLINE_BATCH_SIZE).forEach { batch ->
            val result = attempt { repository.sparklines(config, batch) }
            val lines = result.getOrNull()?.associateBy(QuoteSparkline::instrumentId)
            val now = SystemClock.elapsedRealtime()
            if (result.isSuccess && lines == null) {
                val missing = CachedSparkline(retryAtMs = now + 1.minutes.inWholeMilliseconds)
                ids.forEach { sparklineCache[it] = missing }
                publish()
                return
            }
            for (id in batch) {
                val cached = sparklineCache[id] ?: CachedSparkline()
                sparklineCache[id] = cached.refreshed(lines?.get(id), result.isFailure, now)
            }
            publish()
        }
    }

    fun setBookmarked(item: NewsItem, saved: Boolean) {
        viewModelScope.launch {
            attempt { repository.bookmarks.setSaved(item, saved) }
                .onFailure { _announcements.send("收藏更新失败，请重试。") }
        }
    }

    fun addInstrument(instrument: Instrument, index: Int? = null) {
        viewModelScope.launch {
            attempt { repository.addWatchlist(instrument, index) }.onFailure {
                _announcements.send(connectionError(it, "暂时无法添加自选。"))
            }
        }
    }

    fun removeInstrument(instrument: Instrument, onRemoved: () -> Unit) {
        viewModelScope.launch {
            attempt { repository.removeWatchlist(instrument.id) }
                .onSuccess { onRemoved() }
                .onFailure { _announcements.send(connectionError(it, "暂时无法移除自选。")) }
        }
    }

    fun changeDemo(value: Boolean) {
        requestConnection {
            repository.setDemoMode(value)
            resolveConnection()
        }
    }
    fun changeColors(value: Boolean) = updateSettings { it.copy(redUp = value) }
    fun changeTheme(value: ThemeMode) = updateSettings { it.copy(theme = value) }
    fun changeDynamicColor(value: Boolean) = updateSettings { it.copy(dynamicColor = value) }

    private fun updateSettings(transform: (AppSettings) -> AppSettings) {
        viewModelScope.launch { repository.updateSettings(transform) }
    }

    fun saveServer(address: String, token: String?, finishWelcome: Boolean = false) {
        if (_connection.value.busy) return
        val url = normalizedServerBase(address)?.toString()?.trimEnd('/')
        if ((address.isNotBlank() || finishWelcome) && url == null) {
            _connection.update { it.copy(title = "请输入完整的 HTTP 或 HTTPS 地址", details = emptyList(), error = true) }
            return
        }
        requestConnection(refreshData = true) {
            if (finishWelcome) repository.testConnection(requireNotNull(normalizedServerBase(address)), token)
            repository.saveServerSettings(url.orEmpty(), token)
            if (finishWelcome) repository.completeWelcome()
            _connection.value = ConnectionUiState(busy = true)
            resolveConnection(probeWhileDemo = true)
        }
    }

    fun lanAccessDenied() {
        _connection.update { it.copy(title = "请先允许局域网访问。", details = emptyList(), needsLanPermission = true, error = true) }
    }

    fun retryConnection() {
        requestConnection(refreshData = true) {
            resolveConnection(probeWhileDemo = true)
        }
    }

    fun testServer(address: String, token: String?) {
        if (_connection.value.busy) return
        val url = normalizedServerBase(address)
        if (url == null) {
            _connection.update { it.copy(title = "请输入完整的 HTTP 或 HTTPS 地址", details = emptyList(), error = true) }
            return
        }
        requestConnection {
            val result = repository.testConnection(url, token)
            val info = result.serverInfo
            _connection.value.copy(
                busy = false,
                title = "连接成功 · ${result.latencyMs} 毫秒",
                details = buildList {
                    info.version?.let { add("服务器版本 ${it}") }
                    info.scorer?.let { add("评分服务 ${it}") }
                    info.lastIngestAt?.let { add("最近采集 ${formatLocalDateTime(it)}") }
                    info.newsCount24h?.let { add("过去 24 小时共 ${it} 条热点") }
                    info.publicUrl?.let { add("公网地址 ${it}") }
                    if (info.lanUrls.isNotEmpty()) add("局域网地址 ${info.lanUrls.joinToString("、")}")
                },
            )
        }
    }

    private suspend fun resolveConnection(probeWhileDemo: Boolean = false): ConnectionUiState {
        val resolved = repository.ensureConnection(probeWhileDemo)
        val active = resolved.connection
        if (active != null) {
            if (_connection.value.active?.address != active.address) {
                _announcements.trySend("已连接 · ${active.channel.label}")
            }
            return ConnectionUiState(active = active)
        }
        val title = when {
            resolved.unauthorized -> httpConnectionError(resolved.httpStatus)
            resolved.tokenlessRejection != null -> tokenlessRejectionMessage(resolved.tokenlessRejection)
            resolved.healthRejection != null -> healthRejectionMessage(resolved.healthRejection)
            else -> httpConnectionError(resolved.httpStatus)
        } ?: when {
            resolved.needsLanPermission -> "请先允许局域网访问。"
            resolved.demoSelected && !resolved.unavailable -> "演示数据已开启"
            else -> UNREACHABLE_SERVER
        }
        return ConnectionUiState(
            title = title,
            details = if (title == UNREACHABLE_SERVER) listOf(EXTERNAL_NETWORK_HINT) else emptyList(),
            error = resolved.httpStatus != null || resolved.unavailable,
            needsLanPermission = resolved.needsLanPermission,
            demoSelected = resolved.demoSelected,
            unavailable = resolved.unavailable,
        )
    }

    private fun requestConnection(
        refreshData: Boolean = false,
        request: suspend () -> ConnectionUiState,
    ) {
        if (_connection.value.busy) return
        val previous = _connection.value
        _connection.value = previous.copy(busy = true, title = null, details = emptyList(), error = false)
        viewModelScope.launch {
            _connection.value = attempt { request() }.getOrElse {
                _connection.value.copy(
                    busy = false, title = connectionError(it), details = emptyList(), error = true,
                )
            }
            if (!initialConnectionComplete.value) {
                initialConnectionComplete.value = repository.welcomeCompleted.first()
            }
            if (refreshData && initialConnectionComplete.value) {
                refreshWatchAndDetails()
                hotFeed.poll()
            }
        }
    }

    private data class RefreshRequest(
        val sequence: Int = 0,
        val showIndicator: Boolean = false,
        val forceMarketOverview: Boolean = false,
    )
    private data class WatchNewsRequest(
        val settings: AppSettings,
        val ids: Set<String>,
        val finished: TimeSource.Monotonic.ValueTimeMark,
    )

    private companion object {
        const val HOT_FILTERS = "hot_filters"
    }
}

internal fun AppSettings.dataPreferences() = copy(
    redUp = true, theme = ThemeMode.SYSTEM, dynamicColor = true, manualServerUrl = "",
)

internal inline fun <T> attempt(block: () -> T): Result<T> = try {
    Result.success(block())
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    Result.failure(error)
}

private const val UNREACHABLE_SERVER = "无法连接服务器，请检查地址、局域网或 Tailscale。"

private fun httpConnectionError(status: Int?): String? = when (status) {
    401, 403 -> "访问令牌无效或未填写。"
    in 500..599 -> "服务器内部错误。"
    else -> null
}

internal fun connectionError(error: Throwable, fallback: String? = null): String {
    val causes = generateSequence(error) { it.cause }
    httpConnectionError(causes.filterIsInstance<HttpException>().firstOrNull()?.code())?.let { return it }
    if (fallback == null && causes.any { it is IOException }) return UNREACHABLE_SERVER
    return (error as? DataUnavailableException)?.message ?: fallback ?: "连接失败，请检查地址和网络。"
}
