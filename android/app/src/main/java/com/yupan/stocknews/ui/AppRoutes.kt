package com.yupan.stocknews.ui

import android.net.Uri
import androidx.lifecycle.SavedStateHandle
import com.yupan.stocknews.data.DigestKind
import kotlinx.coroutines.flow.update

internal object AppRoutes {
    const val HOT = "hot"
    const val WATCHLIST = "watchlist"

    fun news(id: String) = "news/${Uri.encode(id)}"
    fun stock(id: String) = "stock/${Uri.encode(id)}"
    fun digest(kind: DigestKind) = "digest/${kind.wire}"

    fun openDetail(route: String, currentRoute: String?, state: SavedStateHandle, navigate: (String) -> Unit) {
        if (route != currentRoute) navigate(route)
        else if (route.startsWith("news/")) state.refreshNewsDetail()
    }
}

internal val SavedStateHandle.newsDetailRefresh get() = getMutableStateFlow("news_detail_refresh", 0)

internal fun SavedStateHandle.refreshNewsDetail() = newsDetailRefresh.update { it + 1 }
