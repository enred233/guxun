package com.yupan.stocknews.notifications

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.yupan.stocknews.data.AlertFeed
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.data.MarketDigest
import com.yupan.stocknews.data.wireJson
import java.time.Instant
import java.time.LocalTime
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map

private val Context.impactReminderPreferences by preferencesDataStore(name = "impact_reminders")

internal data class ReminderPoll(val since: Instant, val activated: Instant, val preferences: ImpactReminderPreferences)

internal class ImpactReminderStore(context: Context) {
    private val store = context.applicationContext.impactReminderPreferences
    private val defaults = ImpactReminderPreferences()

    val preferences = store.data.map(::readPreferences).distinctUntilChanged()

    private fun readPreferences(values: Preferences): ImpactReminderPreferences =
        ImpactReminderPreferences(
            enabled = values[enabled] ?: (values[activatedAt] != null),
            watchlistOnly = values[watchlistOnly] ?: defaults.watchlistOnly,
            quietEnabled = values[quietEnabled] ?: (values[quietStart] == null || values[quietStart] != values[quietEnd]),
            quietStart = values[quietStart]?.toLocalTime() ?: defaults.quietStart,
            quietEnd = values[quietEnd]?.toLocalTime() ?: defaults.quietEnd,
            permissionRequested = values[permissionRequested] ?: defaults.permissionRequested,
            morningEnabled = values[digestEnabledKey(DigestKind.MORNING)] ?: false,
            closeEnabled = values[digestEnabledKey(DigestKind.CLOSE)] ?: false,
        )

    suspend fun setEnabled(value: Boolean) {
        store.edit {
            it[enabled] = value
            if (!value) {
                it.remove(activatedAt)
                it.remove(lastCheck)
            }
        }
    }

    suspend fun setDigestEnabled(kind: DigestKind, enabled: Boolean) {
        store.edit { it[digestEnabledKey(kind)] = enabled }
    }

    fun latestDigest(kind: DigestKind) = store.data.map { values ->
        values[digestContentKey(kind)]?.let { wireJson.decodeFromString<MarketDigest>(it) }
    }.distinctUntilChanged()

    suspend fun reserveDigest(kind: DigestKind, target: Instant, digest: MarketDigest): Boolean {
        var reserved = false
        val delivered = longPreferencesKey("digest_${kind.wire}_delivered")
        store.edit { values ->
            if (readPreferences(values).digestEnabled(kind) && values[delivered] != target.toEpochMilli() &&
                inDigestWindow(target, Instant.now())
            ) {
                values[digestContentKey(kind)] = wireJson.encodeToString(digest)
                values[delivered] = target.toEpochMilli()
                reserved = true
            }
        }
        return reserved
    }

    suspend fun updateAvailability(systemAllowed: Boolean): Boolean {
        val updated = store.edit { values ->
            val selected = readPreferences(values).enabled
            values[enabled] = selected
            if (systemAllowed && selected) {
                if (values[activatedAt] == null) {
                    values[activatedAt] = Instant.now().toEpochMilli()
                }
            } else {
                values.remove(activatedAt)
                values.remove(lastCheck)
            }
        }
        return updated[activatedAt] != null
    }

    suspend fun setWatchlistOnly(value: Boolean) {
        store.edit {
            if (readPreferences(it).watchlistOnly == value) return@edit
            it[watchlistOnly] = value
            it[lastCheck] = Instant.now().toEpochMilli()
        }
    }

    suspend fun setQuietEnabled(value: Boolean) {
        store.edit {
            it[quietEnabled] = value
            if (value && readPreferences(it).quietStart == readPreferences(it).quietEnd) {
                it.remove(quietStart)
                it.remove(quietEnd)
            }
        }
    }

    suspend fun markPermissionRequested() {
        store.edit { it[permissionRequested] = true }
    }

    suspend fun pollWindow(): ReminderPoll? {
        val values = store.data.first()
        val activated = values[activatedAt]?.let(Instant::ofEpochMilli) ?: return null
        val since = values[lastCheck]?.let(Instant::ofEpochMilli) ?: activated
        return ReminderPoll(maxOf(since, activated), activated, readPreferences(values))
    }

    suspend fun reserveBatch(
        feed: AlertFeed,
        watchedIds: Set<String>,
        poll: ReminderPoll,
        startedAt: Instant,
    ): ReminderBatch? {
        var batch: ReminderBatch? = null
        store.edit { values ->
            val current = readPreferences(values)
            val activated = values[activatedAt] ?: return@edit
            val since = maxOf(activated, values[lastCheck] ?: activated)
            if (!current.enabled || current.isQuietAt(LocalTime.now()) || current.watchlistOnly != poll.preferences.watchlistOnly ||
                activated != poll.activated.toEpochMilli() || since != poll.since.toEpochMilli()
            ) return@edit
            val now = Instant.now()
            val history = values[deliveries]?.let { wireJson.decodeFromString<List<ReminderDelivery>>(it) }.orEmpty()
            val seen = values[seenEvents].orEmpty() + values[legacyNotifiedIds].orEmpty().map { "id:$it" }
            val selection = selectReminderBatch(feed.items, watchedIds, poll.activated, now, current, history, seen, feed.legacy)
            values[lastCheck] = maxOf(values[lastCheck] ?: 0L, startedAt.toEpochMilli())
            if (selection.seenKeys != values[seenEvents].orEmpty()) values[seenEvents] = selection.seenKeys
            values.remove(legacyNotifiedIds)
            selection.batch?.let { selected ->
                // Reserve before posting so an interrupted or overlapping poll cannot send these alerts twice.
                values[deliveries] = wireJson.encodeToString(history.recentAt(now) + selected.delivery(now))
                batch = selected
            }
        }
        return batch
    }

    private fun Int.toLocalTime(): LocalTime? =
        takeIf { it in 0 until 24 * 60 }?.let { LocalTime.of(it / 60, it % 60) }

    private companion object {
        fun digestEnabledKey(kind: DigestKind) = booleanPreferencesKey("digest_${kind.wire}_enabled")
        fun digestContentKey(kind: DigestKind) = stringPreferencesKey("digest_${kind.wire}_content")
        val enabled = booleanPreferencesKey("enabled")
        val watchlistOnly = booleanPreferencesKey("watchlist_only")
        val quietEnabled = booleanPreferencesKey("quiet_enabled")
        val seenEvents = stringSetPreferencesKey("seen_events")
        val lastCheck = longPreferencesKey("last_check_ms")
        val quietStart = intPreferencesKey("quiet_start")
        val quietEnd = intPreferencesKey("quiet_end")
        val permissionRequested = booleanPreferencesKey("permission_requested")
        val activatedAt = longPreferencesKey("activated_at_ms")
        val deliveries = stringPreferencesKey("delivery_history")
        val legacyNotifiedIds = stringSetPreferencesKey("notified_ids")
    }
}
