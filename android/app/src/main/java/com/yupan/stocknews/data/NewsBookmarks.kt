package com.yupan.stocknews.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable

internal val Context.bookmarkPreferences by preferencesDataStore(name = "news_bookmarks")

@Serializable
internal data class NewsBookmark(val item: NewsItem, val savedAtMillis: Long)

internal class NewsBookmarks(private val preferences: DataStore<Preferences>) {
    private val articles = stringPreferencesKey("articles")

    val entries = preferences.data.catch { error ->
        if (error is IOException) emit(emptyPreferences()) else throw error
    }.map(::read).flowOn(Dispatchers.IO)

    suspend fun setSaved(item: NewsItem, saved: Boolean): Unit = withContext(Dispatchers.IO) {
        preferences.edit { values ->
            val previous = read(values)
            if (previous.any { it.item.id == item.id } == saved) return@edit
            val next = if (saved) {
                (listOf(NewsBookmark(item, System.currentTimeMillis())) + previous)
                    .sortedByDescending { it.savedAtMillis }.take(200)
            } else {
                previous.filterNot { it.item.id == item.id }
            }
            values[articles] = wireJson.encodeToString(next)
        }
    }

    private fun read(values: Preferences): List<NewsBookmark> =
        values[articles]?.let { wireJson.decodeFromString<List<NewsBookmark>>(it) }.orEmpty()
}
