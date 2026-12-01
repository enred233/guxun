package com.yupan.stocknews.widgets

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.QuoteTiming
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.wireJson
import java.io.IOException
import kotlinx.coroutines.flow.catch
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException

private val Context.widgetPreferences by preferencesDataStore(name = "home_widgets")

@Serializable
internal data class WidgetHeadline(
    val id: String,
    val title: String,
    val signal: Signal,
    val impact: Double,
    val unverified: Boolean = false,
)

@Serializable
internal data class WidgetStock(
    val id: String,
    val name: String,
    val changePct: Double?,
    val updatedAtMillis: Long? = null,
    val timing: QuoteTiming? = null,
    val last: Double? = null,
    val currency: Currency? = null,
)

@Serializable
internal data class WidgetSnapshot<T>(val server: String, val updatedAt: String?, val items: List<T>)

internal class WidgetCache(context: Context) {
    private val store = context.applicationContext.widgetPreferences
    val data = store.data.catch { error ->
        if (error is IOException) emit(emptyPreferences()) else throw error
    }

    fun headlines(values: Preferences, settings: AppSettings): WidgetSnapshot<WidgetHeadline>? =
        read(values, settings, "hot")

    fun stocks(values: Preferences, settings: AppSettings): WidgetSnapshot<WidgetStock>? =
        read(values, settings, "watch")

    suspend fun save(
        settings: AppSettings,
        hot: WidgetSnapshot<WidgetHeadline>?,
        watch: WidgetSnapshot<WidgetStock>?,
    ) {
        store.edit { values ->
            hot?.let { values[key(settings, "hot")] = wireJson.encodeToString(it) }
            watch?.let { values[key(settings, "watch")] = wireJson.encodeToString(it) }
        }
    }

    private inline fun <reified T> read(
        values: Preferences,
        settings: AppSettings,
        name: String,
    ): WidgetSnapshot<T>? {
        val encoded = values[key(settings, name)] ?: return null
        return try {
            wireJson.decodeFromString<WidgetSnapshot<T>>(encoded).takeIf { it.server == settings.widgetServer }
        } catch (_: SerializationException) {
            null
        }
    }

    private fun key(settings: AppSettings, name: String) =
        stringPreferencesKey(if (settings.demoMode) "${name}_demo" else "${name}_live")
}

internal val AppSettings.widgetServer: String get() = if (demoMode) "" else serverUrl.trimEnd('/')
