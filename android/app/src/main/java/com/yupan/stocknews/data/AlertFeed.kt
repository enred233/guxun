package com.yupan.stocknews.data

import java.time.Instant
import retrofit2.HttpException

internal data class AlertFeed(val items: List<NewsItem>, val legacy: Boolean = false)

internal suspend fun StockApi.fetchAlerts(since: Instant, threshold: Int, watchlistOnly: Boolean): AlertFeed {
    suspend fun alertsPage(cursor: String?) = alerts(since.toString(), threshold, watchlistOnly, cursor)
    suspend fun legacyPage(cursor: String?) = news(null, null, watchlistOnly, true, "impact", 100, cursor, hours = 2)

    val firstPage = try {
        alertsPage(null)
    } catch (error: HttpException) {
        if (error.code() != 404) throw error
        error.response()?.errorBody()?.close()
        return AlertFeed(collectPages(legacyPage(null), ::legacyPage), legacy = true)
    }
    return AlertFeed(collectPages(firstPage, ::alertsPage))
}

private suspend fun collectPages(first: NewsListResponse, load: suspend (String) -> NewsListResponse): List<NewsItem> {
    val items = first.items.toMutableList()
    val visited = mutableSetOf<String>()
    var cursor = first.nextCursor
    while (cursor != null) {
        if (!visited.add(cursor)) throw DataUnavailableException("提醒分页游标重复，本轮未能完整加载。")
        val page = load(cursor)
        items += page.items
        cursor = page.nextCursor
    }
    return items
}
