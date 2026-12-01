package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.NewsFeed
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.matchesRumorFilter
import com.yupan.stocknews.ui.attempt
import com.yupan.stocknews.ui.connectionError
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

internal data class HotQuery(val settings: AppSettings, val filters: HotFilters, val ids: List<String>)

internal class HotFeed(
    private val scope: CoroutineScope,
    private val state: MutableStateFlow<HotUiState>,
    private val getPage: suspend (HotQuery, String?) -> NewsFeed,
) {
    private data class Refresh(val sequence: Int = 0, val showIndicator: Boolean = false)

    private class PageRequest(val query: HotQuery) {
        val newerItems = mutableMapOf<String, NewsItem?>()

        fun reconcile(feed: NewsFeed): NewsFeed {
            if (newerItems.isEmpty()) return feed
            val excluded = feed.excludedIds.filterTo(mutableSetOf()) { newerItems[it] == null }
            val items = feed.items.mapNotNull { item ->
                newerItems.getOrDefault(item.id, item).also { if (it == null) excluded.add(item.id) }
            }
            return feed.copy(items = items, excludedIds = excluded)
        }
    }

    private val requests = MutableStateFlow(Refresh())
    private val pageRequests = mutableListOf<PageRequest>()
    private var loading = false
    private var pageJob: Job? = null
    var currentQuery: HotQuery? = null
        private set

    suspend fun collect(queries: Flow<HotQuery>) {
        combine(queries.distinctUntilChanged(), requests, ::Pair).collectLatest { (query, refresh) ->
            loading = true
            try {
                loadHot(query, refresh.showIndicator)
            } finally {
                loading = false
            }
        }
    }

    fun refresh() {
        requests.update { Refresh(it.sequence + 1, showIndicator = true) }
    }

    fun poll() {
        if (!loading && currentQuery?.settings?.demoMode == false) {
            requests.update { Refresh(it.sequence + 1) }
        }
    }

    fun onLiveDetail(settings: AppSettings, item: NewsItem, detailVerdictChanged: Boolean) {
        val query = currentQuery ?: return
        if (query.settings != settings || settings.demoMode) return
        val before = state.value
        val filters = query.filters
        val matching = item.takeIf { it.matchesRumorFilter(filters.onlyRumors, filters.includeRumors) }
        pageRequests.filter { it.query == query }.forEach { it.newerItems[item.id] = matching }
        val revised = before.reviseItems { old ->
            if (old.id != item.id || old.rumorStatus == item.rumorStatus) old else matching
        }
        if (!detailVerdictChanged && before == revised) return
        // An outstanding cursor request may still contain the verdict from before the detail load.
        val restartPage = pageJob?.isActive == true
        if (restartPage) pageJob?.cancel()
        state.value = revised.copy(loadingMore = false)
        requests.update { Refresh(it.sequence + 1, showIndicator = before.refreshing) }
        if (restartPage) loadMoreHot()
    }

    private suspend fun loadPage(query: HotQuery, cursor: String?): NewsFeed {
        val request = PageRequest(query)
        pageRequests.add(request)
        try {
            val feed = getPage(query, cursor)
            currentCoroutineContext().ensureActive()
            if (feed.source != DataSource.LIVE) return feed
            val revised = request.reconcile(feed)
            // A cursor fixes the ordering, but its rows reflect when the server read them.
            // Keep newer revisions only for requests that were already in flight.
            for (older in pageRequests.takeWhile { it !== request }.filter { it.query == query }) {
                revised.items.forEach { older.newerItems[it.id] = it }
                revised.excludedIds.forEach { older.newerItems[it] = null }
            }
            return revised
        } finally {
            pageRequests.remove(request)
        }
    }

    private suspend fun loadHot(query: HotQuery, showIndicator: Boolean) {
        val previous = state.value
        val sameQuery = query == currentQuery
        if (sameQuery && !showIndicator && previous.source == HotSource.Live) {
            attempt { loadPage(query, null) }.fold(
                onSuccess = { feed -> state.update { it.stagePage(feed) } },
                onFailure = { state.update { it.copy(source = HotSource.Cache, refreshing = false) } },
            )
            return
        }
        pageJob?.cancel()
        currentQuery = query
        state.value = if (sameQuery && (previous.items.isNotEmpty() || !showIndicator)) {
            previous.copy(refreshing = showIndicator, loadingMore = false, nextCursor = null)
        } else {
            HotUiState(filters = query.filters, refreshing = true)
        }
        val result = attempt { loadPage(query, null) }
        result.fold(
            onSuccess = { feed ->
                if (sameQuery && previous.updatedAt != null && feed.source == DataSource.CACHE) {
                    state.value = previous.stagePage(feed).copy(loadingMore = false)
                    return@fold
                }
                state.value = HotUiState(
                    filters = query.filters,
                    items = feed.items,
                    updatedAt = feed.updatedAt,
                    manualUpdateAt = feed.updatedAt.takeIf { sameQuery && showIndicator && feed.source != DataSource.CACHE },
                    source = when (feed.source) {
                        DataSource.LIVE -> HotSource.Live
                        DataSource.DEMO -> HotSource.Demo
                        DataSource.CACHE -> HotSource.Cache
                        DataSource.TENCENT -> HotSource.Unavailable
                    },
                    nextCursor = feed.nextCursor,
                    instrumentNames = if (sameQuery) state.value.instrumentNames else emptyMap(),
                )
            },
            onFailure = { error ->
                state.value = if (sameQuery && previous.updatedAt != null) {
                    previous.copy(
                        source = HotSource.Cache, refreshing = false, loadingMore = false,
                        nextCursor = previous.nextCursor.takeIf { previous.tailToRejoin != null },
                        error = connectionError(error, "暂时无法更新热点。"),
                        instrumentNames = state.value.instrumentNames,
                    )
                } else {
                    HotUiState(
                        filters = query.filters,
                        source = HotSource.Unavailable,
                        error = connectionError(error, "请检查网络连接，几分钟后可再次尝试。"),
                    )
                }
            },
        )
    }

    fun acceptPendingHot() {
        val current = state.value
        if (current.pendingPage == null) return
        val accepted = current.acceptPending()
        if (!current.hasLoadedMore || accepted.tailToRejoin != null) pageJob?.cancel()
        state.value = accepted
        if (accepted.tailToRejoin != null) loadMoreHot()
    }

    fun loadMoreHot() {
        val query = currentQuery ?: return
        if (state.value.nextCursor == null || state.value.refreshing || pageJob?.isActive == true) return
        pageJob = scope.launch {
            val visited = mutableSetOf<String>()
            do {
                val cursor = state.value.nextCursor ?: break
                visited.add(cursor)
                state.update { it.copy(loadingMore = true, error = null) }
                val page = attempt { loadPage(query, cursor) }.getOrElse {
                    state.update { it.copy(loadingMore = false, error = "下一页暂时无法加载") }
                    return@launch
                }
                state.update { it.appendPage(page, cursor, visited) }
            } while (state.value.tailToRejoin != null && state.value.error == null)
        }
    }
}
