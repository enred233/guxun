package com.yupan.stocknews.widgets

import android.content.Context
import android.content.Intent
import android.net.Uri
import com.yupan.stocknews.MainActivity

internal object WidgetLinks {
    private const val WIDGET_SCHEME = "stocknews"
    private const val WIDGET_AUTHORITY = "widget"

    fun openHot(context: Context): Intent = open(context, "hot")
    fun openWatchlist(context: Context): Intent = open(context, "watchlist")
    fun openNews(context: Context, id: String): Intent = open(context, "news", id)
    fun openInstrument(context: Context, id: String): Intent = open(context, "stock", id)

    fun opensHotFrom(intent: Intent): Boolean = path(intent) == listOf("hot")
    fun opensWatchlistFrom(intent: Intent): Boolean = path(intent) == listOf("watchlist")
    fun newsIdFrom(intent: Intent): String? = idFrom(intent, "news")
    fun instrumentIdFrom(intent: Intent): String? = idFrom(intent, "stock")

    private fun open(context: Context, route: String, id: String? = null): Intent =
        Intent(context, MainActivity::class.java).apply {
            action = Intent.ACTION_VIEW
            data = Uri.Builder().scheme(WIDGET_SCHEME).authority(WIDGET_AUTHORITY).appendPath(route).apply {
                id?.let(::appendPath)
            }.build()
            flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }

    private fun path(intent: Intent): List<String> = intent.data
        ?.takeIf {
            intent.action == Intent.ACTION_VIEW && it.scheme == WIDGET_SCHEME && it.authority == WIDGET_AUTHORITY
        }
        ?.pathSegments.orEmpty()

    private fun idFrom(intent: Intent, route: String): String? = path(intent)
        .takeIf { it.size == 2 && it[0] == route }?.get(1)?.takeIf(String::isNotBlank)
}
