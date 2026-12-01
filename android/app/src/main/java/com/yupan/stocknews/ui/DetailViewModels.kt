package com.yupan.stocknews.ui

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.QuoteSessionStats
import com.yupan.stocknews.data.QuoteSnapshot
import com.yupan.stocknews.data.StockNewsSummary
import com.yupan.stocknews.data.StockRepository
import com.yupan.stocknews.data.summarizeStockNews
import com.yupan.stocknews.data.validPrice
import com.yupan.stocknews.ui.news.NewsDetailUiState
import java.time.Instant
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

internal fun newsDetailLoads(settings: Flow<AppSettings>, refresh: StateFlow<Int>, foreground: StateFlow<Int>) =
    combine(settings.map(AppSettings::dataPreferences).distinctUntilChanged(), refresh, foreground) { config, _, _ -> config }

class NewsDetailViewModel(
    private val repository: StockRepository,
    private val id: String,
    foregroundRefresh: StateFlow<Int>,
    refresh: StateFlow<Int>,
    private val onLiveDetail: (AppSettings, NewsItem, Boolean) -> Unit,
) : ViewModel() {
    private val _state = MutableStateFlow(NewsDetailUiState())
    val state = _state.asStateFlow()
    private var lastConfig: AppSettings? = null

    init {
        viewModelScope.launch {
            newsDetailLoads(repository.settings, refresh, foregroundRefresh).collectLatest(::load)
        }
    }

    private suspend fun load(config: AppSettings) = coroutineScope {
        val previous = _state.value.takeIf { lastConfig == config && it.item != null } ?: run {
            val saved = repository.bookmarks.entries.first().find { it.item.id == id }
            NewsDetailUiState(item = saved?.item)
        }
        lastConfig = config
        _state.value = previous.copy(loading = true, error = null)
        val result = attempt { repository.newsDetail(config, id) }
        val article = result.getOrElse {
            _state.value = previous.copy(
                loading = false,
                error = if (previous.item != null) "暂时无法更新 · 显示本地内容" else connectionError(it, "暂时无法加载这条热点。"),
            )
            return@coroutineScope
        }
        // An offline feed cache may hold a shorter or older revision than the saved detail.
        val item = if (article.fromCache) previous.item ?: article.item else article.item
        if (!article.fromCache && !config.demoMode) {
            onLiveDetail(config, item, previous.item != null && previous.item.rumorStatus != item.rumorStatus)
        }
        _state.value = previous.copy(
            item = item,
            loading = true,
            error = if (article.fromCache) "服务器暂不可用 · 显示缓存" else null,
        )
        val ids = item.instruments.map { it.instrumentId }.distinct()
        launch {
            val references = item.instruments.asSequence()
                .filterNot { it.instrumentId in previous.instrumentNames }
            repository.resolveNewsInstrumentNames(config, references) { id, name ->
                _state.update { it.copy(instrumentNames = it.instrumentNames + (id to name)) }
            }
        }
        val quotes = launch {
            val snapshot = attempt { repository.quotes(config, ids) }.getOrNull()
            val incoming = snapshot?.items.orEmpty().associateBy(Quote::instrumentId)
            _state.update { previous ->
                previous.copy(quotes = ids.mapNotNull { id ->
                    previous.quotes[id].afterQuoteRefresh(incoming[id])?.let { id to it }
                }.toMap())
            }
        }
        ids.map { instrumentId ->
            async {
                val history = attempt { repository.history(config, instrumentId) }.getOrNull()
                if (history != null) _state.update { it.copy(histories = it.histories + (instrumentId to history)) }
            }
        }.awaitAll()
        quotes.join()
        _state.update { it.copy(loading = false) }
    }
}

data class SearchUiState(
    val query: String = "",
    val results: List<Instrument> = emptyList(),
    val loading: Boolean = false,
    val error: String? = null,
)

class InstrumentSearchViewModel(
    private val repository: StockRepository,
    foregroundRefresh: StateFlow<Int>,
    private val savedState: SavedStateHandle,
) : ViewModel() {
    private val query = savedState.getStateFlow("search_query", "")
    private val _state = MutableStateFlow(SearchUiState())
    val state = _state.asStateFlow()

    private val retries = MutableStateFlow(0)

    init {
        val settings = repository.settings.map(AppSettings::dataPreferences).distinctUntilChanged()
        viewModelScope.launch {
            combine(query, settings, foregroundRefresh, retries) { entered, config, _, _ -> entered to config }
                .collectLatest { (entered, config) ->
                    val trimmed = entered.trim()
                    _state.value = SearchUiState(query = entered, loading = trimmed.isNotEmpty())
                    if (trimmed.isNotEmpty()) {
                        delay(300)
                        attempt { repository.search(config, trimmed) }.fold(
                            onSuccess = { results -> _state.value = SearchUiState(query = entered, results = results) },
                            onFailure = {
                                _state.value = SearchUiState(
                                    query = entered,
                                    error = connectionError(it, "暂时无法搜索标的，请检查网络后重试。"),
                                )
                            },
                        )
                    }
                }
        }
    }

    fun retry() = retries.update { it + 1 }

    fun changeQuery(value: String) {
        _state.value = SearchUiState(query = value, loading = value.isNotBlank())
        savedState["search_query"] = value
    }
}

data class StockUiState(
    val instrument: Instrument? = null,
    val quote: Quote? = null,
    val sessionStats: QuoteSessionStats? = null,
    val range: String = "1d",
    val history: PriceHistory? = null,
    val relatedNews: List<NewsItem> = emptyList(),
    val newsSummary: StockNewsSummary? = null,
    val newsFromCache: Boolean = false,
    val newsUpdatedAt: Instant? = null,
    val newsError: String? = null,
    val historyLoading: Boolean = true,
    val historyError: String? = null,
    val loading: Boolean = true,
    val error: String? = null,
    val serverQuoteMissing: Boolean = false,
)

private fun QuoteSnapshot.pricedQuote(id: String) = items.firstOrNull { it.instrumentId == id && it.last.validPrice() != null }

internal fun StockUiState.withQuoteSnapshot(id: String, snapshot: QuoteSnapshot?): StockUiState {
    val incoming = snapshot?.pricedQuote(id)
    return copy(
        quote = quote.afterQuoteRefresh(incoming),
        sessionStats = if (incoming == null) sessionStats else snapshot.stats[id] ?: incoming.sessionStats,
        serverQuoteMissing = quote == null && snapshot?.source == DataSource.LIVE && snapshot.items.none { it.instrumentId == id },
    )
}

internal fun StockUiState.finishHistory(result: Result<PriceHistory>): StockUiState {
    val incoming = result.getOrNull()
    if (incoming != null && (range != "1d" || incoming.points.isNotEmpty())) {
        return copy(history = incoming, historyError = null, historyLoading = false)
    }
    val previous = history?.takeIf { it.range == range && it.points.isNotEmpty() }
    val problem = result.exceptionOrNull()?.let { connectionError(it, "暂时无法更新走势。") }
    val message = if (previous == null) problem else {
        val latest = previous.points.mapNotNull { parseTimestamp(it.t) }.maxOrNull()
        val time = latest?.let(::formatLocalDateTime) ?: "时间未知"
        "${problem ?: "本次暂无分时数据。"}上次走势截至 $time"
    }
    return copy(history = previous, historyError = message, historyLoading = false)
}

class StockDetailViewModel(
    private val repository: StockRepository,
    private val id: String,
    foregroundRefresh: StateFlow<Int>,
    private val savedState: SavedStateHandle,
) : ViewModel() {
    private val _state = MutableStateFlow(StockUiState())
    val state = _state.asStateFlow()
    private val range = savedState.getStateFlow("stock_range", "1d")
    private val refresh = MutableStateFlow(0)
    private var lastConfig: AppSettings? = null

    init {
        val settings = repository.settings.map(AppSettings::dataPreferences).distinctUntilChanged()
        val queries = combine(settings, refresh, foregroundRefresh) { config, _, _ -> config }
        viewModelScope.launch {
            queries.collectLatest { config ->
                if (config != lastConfig) _state.value = StockUiState(range = range.value)
                lastConfig = config
                coroutineScope {
                    launch { load(config) }
                    range.collectLatest { selected -> loadHistory(config, selected) }
                }
            }
        }
    }

    fun retry() = refresh.update { it + 1 }

    fun changeRange(value: String) {
        savedState["stock_range"] = value
    }

    private suspend fun loadHistory(config: AppSettings, selected: String) {
        _state.update { previous ->
            previous.copy(
                range = selected,
                history = previous.history?.takeIf { it.range == selected },
                historyLoading = true,
                historyError = previous.historyError.takeIf { previous.range == selected },
            )
        }
        val history = attempt { repository.stockHistory(config, id, selected) }
        _state.update { it.finishHistory(history) }
    }

    private suspend fun load(config: AppSettings) = coroutineScope {
        val selected = repository.watchlist.first().firstOrNull { it.id == id }
        _state.update { it.copy(instrument = selected ?: it.instrument, error = null, loading = true) }
        val instrument = async { attempt { repository.instrument(config, id) } }
        val quote = async { attempt { repository.quotes(config, listOf(id)) } }
        launch {
            _state.update { it.copy(newsError = null) }
            attempt { repository.stockNews(config, instrumentId = id) }.fold(
                onSuccess = { news ->
                    _state.update {
                        it.copy(
                            relatedNews = news.items,
                            newsSummary = summarizeStockNews(news.items, id, now = news.updatedAt),
                            newsFromCache = news.source == DataSource.CACHE,
                            newsUpdatedAt = news.updatedAt,
                        )
                    }
                },
                onFailure = {
                    _state.update {
                        it.copy(
                            newsFromCache = it.newsUpdatedAt != null,
                            newsError = "暂时无法更新这只股票的消息。",
                        )
                    }
                },
            )
        }
        val result = instrument.await()
        val quoteResult = quote.await()
        val snapshot = quoteResult.getOrNull()
        _state.update {
            val resolved = result.getOrNull() ?: it.instrument
            it.withQuoteSnapshot(id, snapshot).copy(
                instrument = resolved,
                loading = false,
                error = when {
                    resolved == null -> result.exceptionOrNull()?.let { error ->
                        connectionError(error, "暂时无法加载这只股票。")
                    }
                    snapshot?.source == DataSource.TENCENT -> "服务器暂不可用 · 腾讯行情"
                    else -> quoteResult.exceptionOrNull()?.let { error ->
                        connectionError(error, "暂时无法更新报价。")
                    }
                },
            )
        }
        snapshot?.takeIf { it.source == DataSource.LIVE }?.pricedQuote(id)?.let { quote ->
            val stats = repository.stockSessionStats(quote)
            _state.update { it.copy(sessionStats = stats) }
        }
    }
}
