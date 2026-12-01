package com.yupan.stocknews.data

import android.content.Context
import androidx.datastore.core.DataMigration
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.yupan.stocknews.BuildConfig
import java.io.IOException
import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.map
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import okhttp3.HttpUrl

internal val Context.stockPreferences by preferencesDataStore(
    name = "stock_news",
    produceMigrations = { listOf(LegacyServerSettingsMigration, RetiredTunnelSettingsMigration(packagedServers)) },
)

private val serverUrl = stringPreferencesKey("server_url")
private val manualServerUrl = stringPreferencesKey("manual_server_url")
private val cachedServerUrls = stringSetPreferencesKey("cached_server_urls")
private val lastConnectionCheck = stringPreferencesKey("last_connection_check")
private val apiToken = stringPreferencesKey("api_token")
private val tokenBase = stringPreferencesKey("api_token_base_url")
private val clearedBuiltInTokenBase = stringPreferencesKey("cleared_built_in_token_base")
private val configRevision = longPreferencesKey("server_config_revision")
private val lastWatchlistRemoval = stringPreferencesKey("last_watchlist_removal")
private val retiredTunnelSettingsMigrated = booleanPreferencesKey("retired_tunnel_settings_migrated")

internal object LegacyServerSettingsMigration : DataMigration<Preferences> {
    override suspend fun shouldMigrate(currentData: Preferences) = currentData[configRevision] == null

    override suspend fun migrate(currentData: Preferences): Preferences = currentData.toMutablePreferences().apply {
        val manual = normalizedServerBase(this[manualServerUrl].orEmpty())
        val last = normalizedServerBase(this[serverUrl].orEmpty())
        // Older releases kept one global token and sometimes recorded a different successful server.
        if (!this[apiToken].isNullOrBlank()) {
            if (manual != null && manual == last) this[tokenBase] = manual.toString() else this[apiToken] = ""
        }
        if (this[manualServerUrl] == null && last != null) this[manualServerUrl] = last.toString().trimEnd('/')
        if (manual != null && last != manual) remove(serverUrl)
        remove(cachedServerUrls)
        if (manual == null || last != manual) remove(lastConnectionCheck)
        this[configRevision] = 0L
    }

    override suspend fun cleanUp() = Unit
}

internal class RetiredTunnelSettingsMigration(private val builtInServers: BuiltInServers) : DataMigration<Preferences> {
    override suspend fun shouldMigrate(currentData: Preferences) = currentData[retiredTunnelSettingsMigrated] != true

    override suspend fun migrate(currentData: Preferences): Preferences = currentData.toMutablePreferences().apply {
        val manual = normalizedServerBase(this[manualServerUrl].orEmpty())
        val last = normalizedServerBase(this[serverUrl].orEmpty())
        // Older installs could pin a previously packaged quick tunnel without a user credential.
        val retiredManual = manual != null && builtInServers.isRetiredQuickTunnel(manual) && savedCredential(manual) == null
        if (retiredManual) {
            remove(manualServerUrl)
            remove(apiToken)
            remove(tokenBase)
            remove(lastConnectionCheck)
        }
        if (last != null && builtInServers.isRetiredQuickTunnel(last) && (retiredManual || last != manual)) {
            remove(serverUrl)
            remove(lastConnectionCheck)
        }
        this[retiredTunnelSettingsMigrated] = true
    }

    override suspend fun cleanUp() = Unit
}

private fun Preferences.savedCredential(manual: HttpUrl?): ServerCredential? {
    val token = this[apiToken]?.takeIf(String::isNotBlank) ?: return null
    val owner = normalizedServerBase(this[tokenBase].orEmpty())
    return if (manual != null && manual == owner) ServerCredential(manual, token) else null
}

@Serializable
internal data class PendingWatchChange(val instrumentId: String, val add: Boolean, val revision: String)

internal data class StoredConnectionOptions(
    val settings: AppSettings,
    val cachedAddresses: Set<String>,
    val prefersDemo: Boolean,
)

internal class StockStore(
    private val preferences: DataStore<Preferences>,
    val builtInServers: BuiltInServers,
    private val initialDemoWatchlist: () -> List<Instrument>,
) {
    private val defaults = AppSettings()
    private val safeData = preferences.data.catch { error ->
        if (error is IOException) emit(emptyPreferences()) else throw error
    }

    val settings = safeData.map(::readSettings).distinctUntilChanged()
    private fun readDiagnostics(values: Preferences): ServerDiagnostics? =
        values[lastConnectionCheck]?.let {
            try {
                wireJson.decodeFromString<ServerDiagnostics>(it)
            } catch (_: SerializationException) {
                null
            }
        }
    val connectionDiagnostics = safeData.map(::readDiagnostics).distinctUntilChanged()
    val welcomeCompleted = safeData.map { it[welcomeShown] ?: false }.distinctUntilChanged()
    val watchlist = safeData.map { values ->
        readWatchlist(values, readSettings(values).demoMode)
    }.distinctUntilChanged().flowOn(Dispatchers.IO)

    suspend fun updateSettings(transform: (AppSettings) -> AppSettings) {
        preferences.edit { values ->
            val previous = readSettings(values)
            val next = transform(previous)
            values[redUp] = next.redUp
            values[theme] = next.theme.name
            values[dynamicColor] = next.dynamicColor
            if (next.demoMode != previous.demoMode) values[demoMode] = next.demoMode
        }
    }

    suspend fun setDemoMode(enabled: Boolean) {
        preferences.edit { values -> values[demoMode] = enabled }
    }

    suspend fun completeWelcome() {
        preferences.edit { values -> values[welcomeShown] = true }
    }

    suspend fun savedHotWatchlistOnly(): Boolean? = safeData.first()[hotWatchlistOnly]

    suspend fun saveHotWatchlistOnly(selected: Boolean) {
        preferences.edit { values -> values[hotWatchlistOnly] = selected }
    }

    suspend fun updateServerSettings(address: String, token: String?) {
        preferences.edit { values ->
            val base = normalizedServerBase(address)
            if (address.isNotBlank() && base == null) {
                throw DataUnavailableException("请输入完整的 HTTP 或 HTTPS 地址。")
            }
            val oldManual = normalizedServerBase(values[manualServerUrl].orEmpty())
            val credential = if (token == null) {
                values.savedCredential(oldManual)?.takeIf { it.base == base }
            } else {
                replacementCredential(base, token)
            }
            values[manualServerUrl] = base?.toString()?.trimEnd('/').orEmpty()
            if (credential == null) {
                values.remove(apiToken)
                values.remove(tokenBase)
            } else {
                values[apiToken] = credential.token
                values[tokenBase] = credential.base.toString()
            }
            if (token != null || base != oldManual) values.remove(clearedBuiltInTokenBase)
            if (token?.isBlank() == true && base != null && base in builtInServers.addresses) {
                values[clearedBuiltInTokenBase] = base.toString()
            }
            values[configRevision] = (values[configRevision] ?: 0L) + 1
            values.remove(serverUrl)
            values.remove(cachedServerUrls)
            values.remove(lastConnectionCheck)
        }
    }

    suspend fun connectionOptions(): StoredConnectionOptions {
        val values = safeData.first()
        return StoredConnectionOptions(readSettings(values), values[cachedServerUrls].orEmpty(), values[demoMode] == true)
    }

    fun credentialFor(settings: AppSettings, base: HttpUrl): ServerCredential? =
        if (base == normalizedServerBase(settings.serverUrl)) settings.credential else builtInServers.credentialFor(base)

    suspend fun shareText(item: NewsItem): String {
        // Sharing needs the saved credentials even if the server itself is offline.
        val values = preferences.data.first()
        val settings = readSettings(values)
        val addresses = listOf(settings.serverUrl, settings.manualServerUrl, BuildConfig.DEFAULT_SERVER_URL, BuildConfig.DISCOVERY_URL) +
            BuildConfig.SERVER_CANDIDATES.split(',') + values[cachedServerUrls].orEmpty()
        return newsShareText(item, addresses, listOfNotNull(values[apiToken], BuildConfig.DEFAULT_API_TOKEN))
    }

    suspend fun rememberConnectedServer(
        expected: AppSettings,
        connected: ActiveServerConnection,
        info: ServerInfo,
        leaveDemo: Boolean = false,
    ): Boolean {
        var recorded = false
        preferences.edit { values ->
            val current = readSettings(values)
            val connectedBase = normalizedServerBase(connected.address) ?: return@edit
            val pinned = current.pinnedBase
            if (pinned != null && pinned != connectedBase) return@edit
            if (current.serverConfigRevision != expected.serverConfigRevision || current.serverUrl != expected.serverUrl ||
                current.credential != expected.credential || current.demoMode != expected.demoMode
            ) return@edit
            values[serverUrl] = connected.address
            values[cachedServerUrls] = info.candidateAddresses().toSet()
            if (leaveDemo && current.demoMode) values[demoMode] = false
            values[lastConnectionCheck] = wireJson.encodeToString(
                ServerDiagnostics(
                    address = connected.address,
                    latencyMs = connected.latencyMs,
                    lastSuccessAt = Instant.now().toString(),
                    scorer = info.scorer,
                    lastIngestAt = info.lastIngestAt,
                    generation = (readDiagnostics(values)?.generation ?: 0) + 1,
                ),
            )
            recorded = true
        }
        return recorded
    }

    suspend fun addWatchlist(instrument: Instrument, index: Int?) {
        addWatchlistItems(listOf(instrument), index)
    }

    private fun AppSettings.requireImportTarget(expected: AppSettings) {
        if (demoMode || serverUrl != expected.serverUrl || credential != expected.credential ||
            serverConfigRevision != expected.serverConfigRevision) {
            throw DataUnavailableException("服务器设置已改变，请重新导入。")
        }
    }

    suspend fun requireImportSettings(expected: AppSettings) = settings.first().requireImportTarget(expected)

    suspend fun addWatchlistItems(
        items: List<Instrument>, index: Int? = null, expected: AppSettings? = null,
        syncedRevisions: Set<String>? = null,
    ): Int {
        var added = 0
        preferences.edit { values ->
            val settings = readSettings(values)
            if (expected != null) settings.requireImportTarget(expected)
            val current = readWatchlist(values, settings.demoMode)
            val seen = current.mapTo(mutableSetOf(), Instrument::id)
            val pending = readPending(values)
            val removedDuringImport = pending.filter {
                syncedRevisions != null && !it.add && it.revision !in syncedRevisions
            }.mapTo(mutableSetOf(), PendingWatchChange::instrumentId)
            val additions = items.filter { it.id !in removedDuringImport && seen.add(it.id) }
            if (additions.isEmpty()) return@edit
            val next = current.toMutableList().apply { addAll(index?.coerceIn(0, size) ?: size, additions) }
            values[if (settings.demoMode) demoWatchlist else liveWatchlist] = wireJson.encodeToString<List<Instrument>>(next)
            if (!settings.demoMode) {
                val ids = additions.mapTo(mutableSetOf(), Instrument::id)
                val remaining = pending.filterNot { it.instrumentId in ids }
                val changes = if (syncedRevisions != null) emptyList() else additions.map {
                    PendingWatchChange(it.id, true, UUID.randomUUID().toString())
                }
                values[pendingWatchlist] = wireJson.encodeToString(remaining + changes)
            }
            added = additions.size
        }
        return added
    }

    suspend fun removeWatchlist(id: String) {
        preferences.edit { values ->
            val demo = readSettings(values).demoMode
            val current = readWatchlist(values, demo)
            if (current.none { it.id == id }) return@edit
            values[if (demo) demoWatchlist else liveWatchlist] = wireJson.encodeToString(current.filterNot { it.id == id })
            if (!demo) {
                val change = PendingWatchChange(id, false, UUID.randomUUID().toString())
                values[lastWatchlistRemoval] = change.revision
                values[pendingWatchlist] = wireJson.encodeToString(readPending(values).filterNot {
                    it.instrumentId == id
                } + change)
            }
        }
    }

    suspend fun pendingChanges() = readPending(safeData.first())

    // A concurrent sync can acknowledge a removal and erase it from the pending queue.
    suspend fun lastRemovalRevision() = safeData.first()[lastWatchlistRemoval]

    suspend fun reconcileWatchlist(
        expected: AppSettings,
        remote: List<Instrument>,
        completed: Set<String>,
    ) {
        preferences.edit { values ->
            val current = readSettings(values)
            if (current.demoMode || current.serverUrl != expected.serverUrl || current.credential != expected.credential) {
                return@edit
            }

            val pending = readPending(values).filterNot { it.revision in completed }
            val local = readWatchlist(values, demo = false)
            val desired = remote.associateBy(Instrument::id).toMutableMap()
            val localById = local.associateBy(Instrument::id)
            pending.forEach { change ->
                if (change.add) {
                    localById[change.instrumentId]?.let { desired[change.instrumentId] = it }
                } else {
                    desired.remove(change.instrumentId)
                }
            }
            val order = (local.map(Instrument::id) + remote.map(Instrument::id)).distinct()
            values[liveWatchlist] = wireJson.encodeToString(order.mapNotNull(desired::get))
            values[pendingWatchlist] = wireJson.encodeToString(pending)
        }
    }

    private fun readSettings(values: Preferences): AppSettings {
        val manual = normalizedServerBase(values[manualServerUrl].orEmpty())
        val last = normalizedServerBase(values[serverUrl].orEmpty())
            ?.takeUnless(builtInServers::isRetiredQuickTunnel)
        val base = manual ?: last
        val credential = values.savedCredential(manual) ?: base
            ?.takeUnless { it == manual && it.toString() == values[clearedBuiltInTokenBase] }
            ?.let(builtInServers::credentialFor)
        return defaults.copy(
            serverUrl = base?.toString()?.trimEnd('/').orEmpty(),
            credential = credential,
            demoMode = values[demoMode] ?: defaults.demoMode,
            redUp = values[redUp] ?: defaults.redUp,
            theme = ThemeMode.entries.find { it.name == values[theme] } ?: defaults.theme,
            dynamicColor = values[dynamicColor] ?: defaults.dynamicColor,
            manualServerUrl = manual?.toString()?.trimEnd('/').orEmpty(),
            serverConfigRevision = values[configRevision] ?: 0L,
        )
    }

    private fun readWatchlist(values: Preferences, demo: Boolean): List<Instrument> {
        val list = values[if (demo) demoWatchlist else liveWatchlist]?.let {
            wireJson.decodeFromString<List<Instrument>>(it)
        }
        return list ?: if (demo) initialDemoWatchlist() else emptyList()
    }

    private fun readPending(values: Preferences): List<PendingWatchChange> =
        values[pendingWatchlist]?.let { wireJson.decodeFromString<List<PendingWatchChange>>(it) }.orEmpty()

    private companion object {
        val demoMode = booleanPreferencesKey("demo_mode")
        val welcomeShown = booleanPreferencesKey("welcome_shown")
        val hotWatchlistOnly = booleanPreferencesKey("hot_watchlist_only")
        val redUp = booleanPreferencesKey("red_up")
        val theme = stringPreferencesKey("theme")
        val dynamicColor = booleanPreferencesKey("dynamic_color")
        val liveWatchlist = stringPreferencesKey("watchlist")
        val demoWatchlist = stringPreferencesKey("demo_watchlist")
        val pendingWatchlist = stringPreferencesKey("pending_watchlist")
    }
}
