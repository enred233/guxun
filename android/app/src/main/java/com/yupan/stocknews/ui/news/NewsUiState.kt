package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.NewsFeed
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.Quote
import java.time.Instant

internal const val HOT_CARD_INSTRUMENT_LIMIT = 3

enum class NewsSort(val wireValue: String) {
    Impact("impact"),
    Time("time"),
}

data class HotFilters(
    val market: Market? = null,
    val watchlistOnly: Boolean = false,
    val includeRumors: Boolean = true,
    val sort: NewsSort = NewsSort.Impact,
    val onlyRumors: Boolean = false,
)

enum class HotSource {
    Loading,
    Live,
    Demo,
    Cache,
    Unavailable,
}

data class HotTail(
    val items: List<NewsItem>,
    val nextCursor: String?,
    val earlierHeadlines: List<NewsItem>,
)

data class HotUiState(
    val filters: HotFilters = HotFilters(),
    val items: List<NewsItem> = emptyList(),
    val updatedAt: Instant? = null,
    val source: HotSource = HotSource.Loading,
    val refreshing: Boolean = false,
    val nextCursor: String? = null,
    val hasLoadedMore: Boolean = false,
    val loadingMore: Boolean = false,
    val error: String? = null,
    val instrumentNames: Map<String, String> = emptyMap(),
    val pendingPage: NewsFeed? = null,
    val earlierHeadlines: List<NewsItem> = emptyList(),
    val tailToRejoin: HotTail? = null,
    val manualUpdateAt: Instant? = null,
) {
    val pendingCount: Int get() {
        val pending = pendingPage ?: return 0
        val visible = items.mapTo(HashSet()) { it.id }
        return (pending.items + earlierHeadlines).count { it.id !in visible }
    }
}

// Update every copy that can become visible after accepting new headlines or rejoining a page.
internal fun HotUiState.reviseItems(revision: (NewsItem) -> NewsItem?): HotUiState {
    return copy(
        items = items.mapNotNull(revision),
        pendingPage = pendingPage?.copy(items = pendingPage.items.mapNotNull(revision)),
        earlierHeadlines = earlierHeadlines.mapNotNull(revision),
        tailToRejoin = tailToRejoin?.copy(
            items = tailToRejoin.items.mapNotNull(revision), earlierHeadlines = tailToRejoin.earlierHeadlines.mapNotNull(revision),
        ),
    )
}

private fun HotUiState.applyLivePage(feed: NewsFeed): HotUiState {
    val latest = feed.items.associateBy { it.id }
    return reviseItems { old -> if (old.id in feed.excludedIds) null else latest[old.id] ?: old }
}

internal fun HotUiState.stagePage(feed: NewsFeed): HotUiState {
    if (feed.source == DataSource.CACHE) return copy(source = HotSource.Cache, refreshing = false)
    val revised = applyLivePage(feed)
    if (revised.tailToRejoin != null) return revised
    val visible = revised.items.mapTo(HashSet()) { it.id }
    val latest = feed.items.mapTo(HashSet()) { it.id }
    val earlier = (revised.pendingPage?.items.orEmpty() + revised.earlierHeadlines).filter { it.id !in visible && it.id !in latest }
    val pending = if (earlier.isNotEmpty() || latest.any { it !in visible }) {
        feed.copy(items = feed.items.distinctBy { it.id })
    } else null
    return revised.copy(
        source = HotSource.Live,
        pendingPage = pending,
        earlierHeadlines = earlier,
        updatedAt = if (pending == null) feed.updatedAt else updatedAt,
        refreshing = false,
    )
}

internal fun HotUiState.acceptPending(): HotUiState {
    val page = pendingPage ?: return this
    val existing = items.mapTo(HashSet()) { it.id }
    val gap = items.isNotEmpty() && page.nextCursor != null && page.items.none { it.id in existing }
    return copy(
        items = if (gap) page.items else (page.items + earlierHeadlines + items).distinctBy { it.id },
        tailToRejoin = if (gap) HotTail(items, nextCursor, earlierHeadlines) else null,
        updatedAt = page.updatedAt,
        pendingPage = null,
        earlierHeadlines = emptyList(),
        nextCursor = if (gap || !hasLoadedMore) page.nextCursor else nextCursor,
        loadingMore = !gap && hasLoadedMore && loadingMore,
        error = error.takeIf { !gap && hasLoadedMore },
    )
}

internal fun HotUiState.appendPage(page: NewsFeed, cursor: String, visited: Set<String>): HotUiState {
    val revised = if (page.source == DataSource.LIVE) applyLivePage(page) else this
    return revised.appendItems(page, cursor, visited)
}

private fun HotUiState.appendItems(page: NewsFeed, cursor: String, visited: Set<String>): HotUiState {
    val tail = tailToRejoin
    val next = page.nextCursor?.takeUnless { it == cursor }
    if (tail != null) {
        val known = tail.items.mapTo(HashSet()) { it.id }
        val overlap = page.items.indexOfFirst { it.id in known }
        if (overlap < 0 && page.nextCursor in visited) {
            return copy(loadingMore = false, error = "续页位置重复，请刷新热点")
        }
        val join = overlap >= 0 || next == null
        val beforeTail = if (overlap < 0) page.items else page.items.take(overlap)
        val merged = items + beforeTail + if (join) tail.earlierHeadlines + tail.items else emptyList()
        return copy(
            items = merged.distinctBy { it.id }, hasLoadedMore = true, loadingMore = false,
            tailToRejoin = tail.takeUnless { join }, nextCursor = if (join) tail.nextCursor else next,
        )
    }
    val pendingIds = (pendingPage?.items.orEmpty() + earlierHeadlines).mapTo(HashSet()) { it.id }
    return copy(
        items = (items + page.items.filterNot { it.id in pendingIds }).distinctBy { it.id },
        hasLoadedMore = true, loadingMore = false, nextCursor = next,
    )
}

data class NewsDetailUiState(
    val item: NewsItem? = null,
    val quotes: Map<String, Quote> = emptyMap(),
    val histories: Map<String, PriceHistory> = emptyMap(),
    val loading: Boolean = true,
    val error: String? = null,
    val instrumentNames: Map<String, String> = emptyMap(),
)
