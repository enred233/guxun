package com.yupan.stocknews.data

import android.content.Context
import java.io.File
import java.io.IOException
import java.nio.charset.Charset
import java.time.Instant
import java.time.format.DateTimeParseException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.time.Duration.Companion.minutes
import kotlin.time.TimeSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerializationException
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import retrofit2.HttpException

class StockRepository(context: Context) {
    private val appContext = context.applicationContext
    private val demo = DemoData(appContext.assets)
    private val store = StockStore(appContext.stockPreferences, packagedServers) { demo.initialWatchlist }
    private val cache = NewsCache(File(appContext.cacheDir, "stock_news"))
    private val instrumentNameLocks = List(4) { Mutex() }
    private var overviewSnapshot: CachedMarketSnapshot? = null

    private val publicClient = OkHttpClient.Builder()
        .callTimeout(8, TimeUnit.SECONDS)
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .writeTimeout(8, TimeUnit.SECONDS)
        .build()
    private val backendClient = publicClient.newBuilder()
        .followRedirects(false)
        .followSslRedirects(false)
        .build()
    private val connections = ServerConnections(store, backendClient, appContext::hasLanPermission)
    private val sparklineClient = backendClient.forSparklines()
    @Volatile
    private var currentEndpoint: Endpoint? = null

    val settings = store.settings
    internal val bookmarks = NewsBookmarks(appContext.bookmarkPreferences)

    internal suspend fun shareText(item: NewsItem) = store.shareText(item)
    internal val connectionDiagnostics = store.connectionDiagnostics
    val watchlist = store.watchlist
    internal val welcomeCompleted = store.welcomeCompleted

    internal suspend fun completeWelcome() = store.completeWelcome()

    internal suspend fun savedHotWatchlistOnly(): Boolean? = store.savedHotWatchlistOnly()

    internal suspend fun saveHotWatchlistOnly(selected: Boolean) = store.saveHotWatchlistOnly(selected)

    suspend fun updateSettings(transform: (AppSettings) -> AppSettings) = store.updateSettings(transform)

    suspend fun setDemoMode(enabled: Boolean) = store.setDemoMode(enabled)

    internal suspend fun saveServerSettings(address: String, token: String?) =
        store.updateServerSettings(address, token)

    suspend fun news(
        settings: AppSettings,
        market: Market? = null,
        instrumentId: String? = null,
        watchlistOnly: Boolean = false,
        includeRumors: Boolean = true,
        sort: String = "impact",
        cursor: String? = null,
        foregroundHot: Boolean = false,
        onlyRumors: Boolean = false,
    ): NewsFeed {
        val filter = NewsFilter(market, instrumentId, watchlistOnly, includeRumors || onlyRumors, sort, cursor, onlyRumors)
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            val ordered = if (sort == "time") {
                demo.news.sortedByDescending { instantOrNull(it.publishedAt) }
            } else {
                demo.news.sortedByDescending { it.impactScore }
            }
            NewsFeed(filterItems(ordered, filter), Instant.now(), DataSource.DEMO)
        }
        val address = cacheAddress(settings)
        val key = filter.cacheKey()
        return try {
            val localAdds = watchlistOnly && store.pendingChanges().any(PendingWatchChange::add)
            val requestedAt = Instant.now()
            val page = backend {
                val client = hotTimeout.clientFor(backendClient, foregroundHot && cursor == null)
                api(settings, client).news(
                    market, instrumentId, watchlistOnly && !localAdds, filter.includeRumors,
                    sort, if (localAdds) 100 else pageSize, cursor,
                )
            }
            val fetchedAt = Instant.now()
            cache.savePage(address, key.takeIf { cursor == null }, CachedNewsPage(page, fetchedAt.toString(), requestedAt.toString()))
            val items = filterItems(page.items, filter)
            // A revised row can stop matching a client filter while an older copy is still visible.
            val excludedIds = if (items.size == page.items.size) emptySet() else {
                page.items.map { it.id }.toSet() - items.map { it.id }.toSet()
            }
            NewsFeed(items, fetchedAt, DataSource.LIVE, page.nextCursor, excludedIds)
        } catch (error: DataUnavailableException) {
            val saved = if (cursor == null) {
                cache.readPage(address, key) ?: cache.readPage(address, NewsFilter(sort = sort).cacheKey())
            } else {
                null
            }
            if (saved == null) {
                if (error.cause is IOException) {
                    val message = if (cursor == null) {
                        "服务器暂不可用，没有可显示的热点缓存。"
                    } else {
                        "服务器暂不可用，无法加载更多热点。"
                    }
                    throw DataUnavailableException(message, error)
                }
                throw error
            }
            val refreshed = instantOrNull(saved.updatedAt) ?: Instant.EPOCH
            NewsFeed(filterItems(saved.response.items, filter), refreshed, DataSource.CACHE)
        }
    }

    internal suspend fun backendDiagnostics(settings: AppSettings): BackendDiagnostics? =
        backend { api(settings).fetchDiagnostics() }

    internal suspend fun aboutInfo(settings: AppSettings): ServerInfo? =
        if (settings.demoMode || settings.serverUrl.isBlank()) null else backend { api(settings).serverInfo() }

    internal suspend fun marketMood(settings: AppSettings): MarketMood? =
        if (settings.demoMode || settings.serverUrl.isBlank()) null else backend { api(settings).marketMood() }
            .takeIf { it.mood in setOf("偏多", "偏空", "中性") && it.headline.isNotBlank() }

    internal suspend fun signalStats(settings: AppSettings): SignalStats? =
        if (settings.demoMode || settings.serverUrl.isBlank()) null else backend { api(settings).signalStats(70) }
            .takeIf { it.overall.description() != null && it.last30d.description() != null }

    internal suspend fun alertNews(
        settings: AppSettings, since: Instant, threshold: Int, watchlistOnly: Boolean,
    ): AlertFeed = backend { api(settings).fetchAlerts(since, threshold, watchlistOnly) }

    internal suspend fun cacheAlertArticle(settings: AppSettings, article: NewsItem) =
        cache.saveArticle(cacheAddress(settings), article)

    internal suspend fun tradingDigest(settings: AppSettings, kind: DigestKind, now: Instant): MarketDigest? =
        if (settings.demoMode) null else backend { api(settings).fetchTradingDigest(kind, now) }

    internal suspend fun stockNews(
        settings: AppSettings,
        instrumentId: String? = null,
        followedIds: Set<String> = emptySet(),
    ): NewsFeed {
        val ids = instrumentId?.let(::setOf) ?: followedIds
        fun related(items: List<NewsItem>, now: Instant) = recentStockNews(
            items.filter { item -> item.instruments.any { it.instrumentId in ids } }, now,
        )

        if (settings.demoMode) return withContext(Dispatchers.IO) {
            val now = Instant.now()
            val items = related(demo.news, now).sortedByDescending { instantOrNull(it.publishedAt) }
            NewsFeed(items, now, DataSource.DEMO)
        }
        if (ids.isEmpty()) return NewsFeed(emptyList(), Instant.now(), DataSource.LIVE)

        val key = (listOf("stock-news", instrumentId) + ids.sorted()).joinToString("\u0000")
        val address = cacheAddress(settings)
        val watchlistOnly = instrumentId == null && store.pendingChanges().none(PendingWatchChange::add)
        suspend fun fetchItems(): List<NewsItem> {
            val items = mutableListOf<NewsItem>()
            val seen = mutableSetOf<String?>()
            var cursor: String? = null
            do {
                if (!seen.add(cursor)) throw DataUnavailableException("暂时无法完整加载股票消息。")
                val page = backend {
                    api(settings).news(
                        market = null,
                        instrumentId = instrumentId,
                        watchlistOnly = watchlistOnly,
                        includeRumors = true,
                        sort = "time",
                        limit = 100,
                        cursor = cursor,
                        hours = STOCK_NEWS_HOURS,
                    )
                }
                items += page.items
                cursor = page.nextCursor
            } while (cursor != null)
            return items
        }

        return try {
            val requestedAt = Instant.now()
            val items = try {
                fetchItems()
            } catch (error: DataUnavailableException) {
                if (instrumentId == null) throw error
                fetchItems()
            }
            val now = Instant.now()
            val result = related(items, now)
            cache.savePage(address, key, CachedNewsPage(NewsListResponse(result), now.toString(), requestedAt.toString()))
            NewsFeed(result, now, DataSource.LIVE)
        } catch (error: DataUnavailableException) {
            val saved = cache.readPage(address, key)
                ?: instrumentId?.let { cache.readPage(address, NewsFilter(instrumentId = it).cacheKey()) }
                ?: throw error
            val fetchedAt = instantOrNull(saved.updatedAt) ?: throw error
            if (instrumentId != null) {
                NewsFeed(related(saved.response.items, fetchedAt), fetchedAt, DataSource.CACHE)
            } else {
                val now = Instant.now()
                if (fetchedAt.isBefore(now.minusSeconds(STOCK_NEWS_HOURS * 3600L))) throw error
                NewsFeed(related(saved.response.items, now), fetchedAt, DataSource.CACHE)
            }
        }
    }

    internal suspend fun newsDetail(settings: AppSettings, id: String): NewsArticle {
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            NewsArticle(demo.news.find { it.id == id } ?: throw DataUnavailableException("找不到这条热点。"))
        }
        val address = cacheAddress(settings)
        return try {
            val requestedAt = Instant.now()
            val item = backend { api(settings).newsDetail(id) }
            cache.saveArticle(address, item, requestedAt)
            NewsArticle(item)
        } catch (error: DataUnavailableException) {
            NewsArticle(cache.readArticle(address, id) ?: throw error, fromCache = true)
        }
    }

    internal suspend fun resolveNewsInstrumentNames(
        settings: AppSettings,
        references: Sequence<NewsInstrumentRef>,
        onResolved: (id: String, name: String) -> Unit,
    ): Unit = coroutineScope {
        references.filter { it.reportedName == null }.map(NewsInstrumentRef::instrumentId).distinct().forEach { id ->
            launch { newsInstrumentName(settings, id)?.let { onResolved(id, it) } }
        }
    }

    private suspend fun newsInstrumentName(settings: AppSettings, id: String): String? {
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            demo.instruments.find { it.id == id }?.newsDisplayName()
        }
        val address = normalizedServerBase(settings.serverUrl)?.toString() ?: return null
        // Requests for the same ID share a lock, and at most four lookups can reach the backend at once.
        val lock = instrumentNameLocks[Math.floorMod(id.hashCode(), instrumentNameLocks.size)]
        return lock.withLock {
            cache.readInstrumentName(address, id)?.let { return@withLock it }
            val name = try {
                backend { api(settings).instrument(id) }.newsDisplayName()
            } catch (_: DataUnavailableException) {
                null
            }
            name?.let { cache.saveInstrumentName(address, id, it) }
            name
        }
    }

    suspend fun search(settings: AppSettings, query: String): List<Instrument> {
        val term = query.trim()
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            demo.instruments.filter { instrument ->
                term.isEmpty() || listOf(
                    instrument.id, instrument.symbol, instrument.nameZh.orEmpty(), instrument.nameEn.orEmpty(),
                ).any { it.contains(term, ignoreCase = true) }
            }
        }
        return backend { api(settings).instruments(term, limit = 40).items }
    }

    suspend fun instrument(settings: AppSettings, id: String): Instrument {
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            demo.instruments.find { it.id == id } ?: throw DataUnavailableException("找不到这个标的。")
        }
        return try {
            backend { api(settings).instrument(id) }
        } catch (error: DataUnavailableException) {
            watchlist.first().find { it.id == id } ?: throw error
        }
    }

    suspend fun quotes(settings: AppSettings, ids: List<String>): QuoteSnapshot {
        val source = if (settings.demoMode) DataSource.DEMO else DataSource.LIVE
        if (ids.isEmpty()) return QuoteSnapshot(emptyList(), Instant.now().toString(), source)
        val uniqueIds = ids.distinct()
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            val response = demo.quotes
            val idSet = uniqueIds.toSet()
            val quotes = response.items.filter { it.instrumentId in idSet }
            val stats = quotes.mapNotNull { quote ->
                val points = demo.history(quote.instrumentId, "1d")?.points.orEmpty()
                if (points.isEmpty()) null else quote.instrumentId to QuoteSessionStats(
                    open = points.first().p,
                    high = points.maxOf(PricePoint::p),
                    low = points.minOf(PricePoint::p),
                )
            }.toMap()
            QuoteSnapshot(quotes, response.asOf, DataSource.DEMO, stats)
        }
        return try {
            val response = backend { api(settings).quotes(uniqueIds.joinToString(",")) }
            QuoteSnapshot(response.items, response.asOf, DataSource.LIVE)
        } catch (error: DataUnavailableException) {
            val entries = tencentQuotes(uniqueIds)
            if (entries.isEmpty()) throw error
            val quotes = entries.map { it.quote }
            val asOf = quotes.maxOf { Instant.parse(it.asOf) }.toString()
            QuoteSnapshot(quotes, asOf, DataSource.TENCENT, entries.associate { it.quote.instrumentId to it.stats })
        }
    }

    internal suspend fun sparklines(settings: AppSettings, ids: List<String>): List<QuoteSparkline>? {
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            ids.mapNotNull { id ->
                demo.history(id, "1d")?.let { history ->
                    QuoteSparkline(id, history.points.map(PricePoint::p), history.prevClose, history.points.lastOrNull()?.t)
                }
            }
        }
        return backend { api(settings, sparklineClient).fetchSparklines(ids) }
    }

    internal suspend fun stockSessionStats(quote: Quote): QuoteSessionStats {
        val current = quote.sessionStats
        if (current.open != null && current.high != null && current.low != null) return current
        return quote.sessionStatsWith(tencentQuotes(listOf(quote.instrumentId)).firstOrNull())
    }

    suspend fun history(settings: AppSettings, id: String, range: String = "1d"): PriceHistory {
        if (settings.demoMode) return withContext(Dispatchers.IO) {
            demo.history(id, range) ?: PriceHistory(instrumentId = id, range = range, points = emptyList())
        }
        return backend { api(settings).history(id, range) }
    }

    internal suspend fun stockHistory(settings: AppSettings, id: String, range: String): PriceHistory {
        if (settings.demoMode || range != "1d") return history(settings, id, range)
        return try {
            val recent = history(settings, id, range).latestTradingSession()
            if (recent.points.isEmpty()) publicIntradayHistory(id) ?: recent else recent
        } catch (error: DataUnavailableException) {
            publicIntradayHistory(id) ?: throw error
        }
    }

    private suspend fun publicIntradayHistory(id: String): PriceHistory? {
        val market = marketForInstrument(id) ?: return null
        val symbol = TencentQuotes.symbolFor(id) ?: return null
        return try {
            if (market == Market.US) {
                val ticker = when (val code = symbol.removePrefix("us")) {
                    "IXIC", "DJI" -> "^$code"
                    "SPX" -> "^GSPC"
                    else -> code.replace('.', '-')
                }
                val url = "https://query1.finance.yahoo.com/v8/finance/chart/".toHttpUrl().newBuilder()
                    .addPathSegment(ticker)
                    .addQueryParameter("range", "5d")
                    .addQueryParameter("interval", "5m")
                    .build()
                parseYahooIntraday(fetchText(url, userAgent = "Mozilla/5.0"), id)
            } else {
                val url = "https://web.ifzq.gtimg.cn/appstock/app/day/query".toHttpUrl().newBuilder()
                    .addQueryParameter("code", symbol)
                    .build()
                parseTencentIntraday(fetchText(url, TencentQuotes.charset), id, symbol, market)
            }
        } catch (_: IOException) {
            null
        } catch (_: IllegalArgumentException) {
            null
        }
    }

    internal suspend fun marketOverview(settings: AppSettings, force: Boolean = false): MarketSnapshot {
        if (settings.demoMode) return withContext(Dispatchers.IO) { MarketSnapshot(demo.marketStatus, emptyMap()) }
        val key = cacheAddress(settings) to settings.credential
        val previous = overviewSnapshot?.takeIf { it.endpoint == key }
        if (!force && previous != null && previous.updatedAt.elapsedNow() < 1.minutes) return previous.snapshot

        val overview = try {
            backend { api(settings).marketOverview() }
        } catch (error: DataUnavailableException) {
            if ((error.cause as? HttpException)?.code() == 404) legacyMarketOverview(settings) else null
        }
        val markets = overview?.markets.orEmpty().associateBy(MarketSession::market)
        val estimates = MarketSchedule.estimate()
        val quotesById = overview?.indices.orEmpty().filter { it.changePct?.isFinite() == true }
            .associateBy(Quote::instrumentId).toMutableMap()
        val missing = marketIndexIds.values.filterNot(quotesById::containsKey)
        tencentQuotes(missing).forEach { entry ->
            if (entry.quote.changePct?.isFinite() == true) quotesById[entry.quote.instrumentId] = entry.quote
        }
        val indexQuotes = marketIndexIds.mapNotNull { (market, id) ->
            (quotesById[id] ?: previous?.snapshot?.indexQuotes?.get(market))?.let { market to it }
        }.toMap()
        val snapshot = MarketSnapshot(estimates.map { markets[it.market] ?: it }, indexQuotes)
        overviewSnapshot = CachedMarketSnapshot(key, TimeSource.Monotonic.markNow(), snapshot)
        return snapshot
    }

    private suspend fun legacyMarketOverview(settings: AppSettings): MarketOverviewResponse = coroutineScope {
        val markets = async {
            try {
                backend { api(settings).marketStatus().markets }
            } catch (_: DataUnavailableException) {
                emptyList()
            }
        }
        val indices = try {
            backend { api(settings).quotes(marketIndexIds.values.joinToString(",")).items }
        } catch (_: DataUnavailableException) {
            emptyList()
        }
        MarketOverviewResponse(indices, markets.await())
    }

    suspend fun addWatchlist(instrument: Instrument, index: Int? = null) {
        if (instrument.market == Market.HK && instrument.hkStockConnect != true) {
            throw DataUnavailableException("这只港股不在港股通名单中。")
        }
        if (!instrument.tradableForMainland) throw DataUnavailableException("这只股票不在可自选范围内。")
        store.addWatchlist(instrument, index)
    }

    internal suspend fun importWatchlist(expected: AppSettings, text: String): WatchlistImportResult {
        if (expected.demoMode || expected.serverUrl.isBlank()) throw DataUnavailableException("请先连接真实服务器。")
        val plan = withContext(Dispatchers.Default) {
            parseWatchlistImport(text, watchlist.first().map(Instrument::id))
        }
        // Resolve authoritative eligibility and names before committing any local changes.
        val verified = backend {
            val api = api(expected)
            plan.newItems.mapNotNull { item ->
                val instrument = try {
                    api.instrument(item.id)
                } catch (error: HttpException) {
                    if (error.code() != 404 && error.code() != 422) throw error
                    error.response()?.errorBody()?.close()
                    null
                }
                instrument?.takeIf {
                    it.id == item.id && it.market == item.market && it.symbol == item.symbol &&
                        it.tradableForMainland && (it.market != Market.HK || it.hkStockConnect == true)
                }
            }
        }
        val added = store.addWatchlistItems(verified, expected = expected)
        return WatchlistImportResult(added, plan.skipped + verified.size - added, plan.invalid + plan.newItems.size - verified.size)
    }

    suspend fun removeWatchlist(id: String) = store.removeWatchlist(id)

    suspend fun syncWatchlist(settings: AppSettings) {
        if (settings.demoMode || settings.serverUrl.isBlank()) return
        watchlistSync.withLock {
            val current = this.settings.first()
            if (current.demoMode || current.serverUrl != settings.serverUrl || current.credential != settings.credential) {
                return@withLock
            }
            backend {
                val api = api(settings)
                val completed = mutableSetOf<String>()
                var rejected = false
                for (change in store.pendingChanges()) {
                    val response = if (change.add) {
                        api.addWatchlistItem(AddWatchlistItemRequest(change.instrumentId))
                    } else {
                        api.removeWatchlistItem(change.instrumentId)
                    }
                    val status = response.code()
                    val idempotent = (change.add && status == 409) || (!change.add && status == 404)
                    val invalidInstrument = change.add && (status == 404 || status == 422)
                    if (!response.isSuccessful && !idempotent && !invalidInstrument) throw HttpException(response)
                    response.errorBody()?.close()
                    completed += change.revision
                    rejected = rejected || invalidInstrument
                }
                val remote = api.watchlist().items.map(WatchlistItem::instrument).filter {
                    it.tradableForMainland && (it.market != Market.HK || it.hkStockConnect == true)
                }
                store.reconcileWatchlist(settings, remote, completed)
                if (rejected) throw DataUnavailableException("服务器没有接收部分标的，请重新搜索后添加。")
            }
        }
    }

    internal suspend fun testConnection(address: HttpUrl, token: String?): ConnectionResult =
        backend { connections.testConnection(address, token) }

    internal suspend fun ensureConnection(probeWhileDemo: Boolean = false): ServerConnectionState =
        connections.ensureConnection(probeWhileDemo)

    private fun api(settings: AppSettings, client: OkHttpClient = backendClient): StockApi {
        if (settings.serverUrl.isBlank()) throw DataUnavailableException("尚未设置服务器地址。")
        val address = normalizedServerBase(settings.serverUrl)
            ?: throw DataUnavailableException("请输入有效的服务器地址（http:// 或 https://）。")
        if (client !== backendClient) return serverApi(address, settings.credential, client)
        val existing = currentEndpoint
        if (existing?.address == address && existing.credential == settings.credential) return existing.api
        val api = serverApi(address, settings.credential, backendClient)
        currentEndpoint = Endpoint(address, settings.credential, api)
        return api
    }

    private fun cacheAddress(settings: AppSettings): String = normalizedServerBase(settings.serverUrl).toString()

    private suspend fun tencentQuotes(ids: List<String>): List<TencentQuotes.Entry> {
        val mapped = ids.mapNotNull { id -> TencentQuotes.symbolFor(id)?.let { id to it } }
        return mapped.chunked(60).flatMap { batch ->
            val symbols = batch.joinToString(",") { it.second }
            val url = "https://qt.gtimg.cn/q=$symbols".toHttpUrl()
            try {
                val text = fetchText(url, TencentQuotes.charset, revalidate = true)
                TencentQuotes.parse(text, batch.map { it.first })
            } catch (_: IOException) {
                emptyList()
            }
        }
    }

    private data class CachedMarketSnapshot(
        val endpoint: Pair<String, ServerCredential?>,
        val updatedAt: TimeSource.Monotonic.ValueTimeMark,
        val snapshot: MarketSnapshot,
    )

    private suspend fun fetchText(
        url: HttpUrl, charset: Charset = Charsets.UTF_8, userAgent: String? = null, revalidate: Boolean = false,
    ): String =
        suspendCancellableCoroutine { continuation ->
            val request = Request.Builder().url(url)
            if (revalidate) request.header("Cache-Control", "no-cache")
            if (userAgent != null) request.header("User-Agent", userAgent)
            val call = publicClient.newCall(request.build())
            continuation.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    continuation.resumeWithException(e)
                }

                override fun onResponse(call: Call, response: Response) {
                    response.use {
                        try {
                            if (!it.isSuccessful) throw IOException("HTTP ${it.code}")
                            continuation.resume(it.body.bytes().toString(charset))
                        } catch (error: IOException) {
                            continuation.resumeWithException(error)
                        }
                    }
                }
            })
        }

    private suspend fun filterItems(source: List<NewsItem>, filter: NewsFilter): List<NewsItem> {
        val followed = if (filter.watchlistOnly) watchlist.first().map(Instrument::id).toSet() else null
        return filter.matchingItems(source, followed)
    }

    private suspend fun <T> backend(block: suspend () -> T): T = try {
        block()
    } catch (error: CancellationException) {
        throw error
    } catch (error: DataUnavailableException) {
        throw error
    } catch (error: HttpException) {
        val message = when (error.code()) {
            401, 403 -> "访问令牌无效，请在设置中检查令牌。"
            404 -> "服务器没有找到这条数据。"
            429 -> "请求太频繁，请稍后重试。"
            else -> "服务器暂时无法处理请求。"
        }
        error.response()?.errorBody()?.close()
        throw DataUnavailableException(message, error)
    } catch (error: SerializationException) {
        throw DataUnavailableException("服务器返回的数据格式不正确。", error)
    } catch (error: IOException) {
        throw DataUnavailableException("服务器暂不可用，请检查地址或网络。", error)
    } catch (error: IllegalArgumentException) {
        throw DataUnavailableException("连接配置有误，请检查地址和访问令牌。", error)
    }

    private class Endpoint(val address: HttpUrl, val credential: ServerCredential?, val api: StockApi)

    companion object {
        private val hotTimeout = FirstHotRequestTimeout()
        private const val pageSize = 20
        private val watchlistSync = Mutex()
        private val marketIndexIds = mapOf(Market.A to "000001.SH", Market.HK to "HSI.HK", Market.US to "IXIC.US")
    }
}

internal data class NewsFilter(
    val market: Market? = null,
    val instrumentId: String? = null,
    val watchlistOnly: Boolean = false,
    val includeRumors: Boolean = true,
    val sort: String = "impact",
    val cursor: String? = null,
    val onlyRumors: Boolean = false,
) {
    // Pages are cached before client filtering. Both inclusive modes reuse the same wire response.
    fun cacheKey() = listOf(market, instrumentId, watchlistOnly, includeRumors, sort, cursor).joinToString("\u0000")

    fun matchingItems(source: List<NewsItem>, followed: Set<String>?): List<NewsItem> = source.filter { item ->
        item.matchesRumorFilter(onlyRumors, includeRumors) &&
            (market == null || item.instruments.any { (it.market ?: marketForInstrument(it.instrumentId)) == market }) &&
            (instrumentId == null || item.instruments.any { it.instrumentId == instrumentId }) &&
            (followed == null || item.instruments.any { it.instrumentId in followed })
    }
}

internal fun NewsItem.matchesRumorFilter(onlyRumors: Boolean, includeRumors: Boolean): Boolean =
    (!onlyRumors || isRumor || resolution != null) && (includeRumors || !unverified)

internal fun instantOrNull(value: String): Instant? = try {
    Instant.parse(value)
} catch (_: DateTimeParseException) {
    null
}
