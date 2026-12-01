package com.yupan.stocknews.data

import java.time.Instant
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.decodeFromJsonElement
import retrofit2.HttpException
import retrofit2.Response

@Serializable
internal data class BackupItem(
    val id: String,
    val symbol: String,
    val market: Market,
    @SerialName("name_zh") val nameZh: String? = null,
    @SerialName("name_en") val nameEn: String? = null,
)

@Serializable
private data class WatchlistBackup(val version: Int, val items: List<BackupItem>)

internal fun exportWatchlist(instruments: List<Instrument>): String =
    wireJson.encodeToString(WatchlistBackup(1, instruments.map {
        BackupItem(it.id, it.symbol, it.market, it.nameZh, it.nameEn)
    }))

private val mainlandSymbol = Regex("[0-9]{6}")
private val hongKongSymbol = Regex("[0-9]{5}")
private val usSymbol = Regex("[A-Z][A-Z0-9]*([.-][A-Z0-9]+)*")

private fun BackupItem.valid(): Boolean {
    if (id.length > 32 || id.substringBeforeLast('.') != symbol) return false
    val suffix = id.substringAfterLast('.', "")
    return when (market) {
        Market.A -> suffix in setOf("SH", "SZ", "BJ") && symbol.matches(mainlandSymbol)
        Market.HK -> suffix == "HK" && symbol.matches(hongKongSymbol)
        Market.US -> suffix == "US" && symbol.matches(usSymbol)
    }
}

internal data class WatchlistImport(val items: List<BackupItem>, val skipped: Int, val invalid: Int)

internal fun parseWatchlistImport(text: String): WatchlistImport {
    val document = try {
        wireJson.parseToJsonElement(text) as? JsonObject
    } catch (_: SerializationException) {
        null
    } ?: throw DataUnavailableException("请输入有效的自选备份 JSON。")
    if (document["version"] != JsonPrimitive(1)) throw DataUnavailableException("仅支持版本 1 的自选备份。")
    val items = document["items"] as? JsonArray ?: throw DataUnavailableException("备份缺少 items 数组。")

    val seen = mutableSetOf<String>()
    var skipped = 0
    var invalid = 0
    val additions = buildList {
        for (element in items) {
            val item = try {
                wireJson.decodeFromJsonElement<BackupItem>(element)
            } catch (_: SerializationException) {
                null
            }
            when {
                item == null || !item.valid() -> invalid++
                !seen.add(item.id) -> skipped++
                else -> add(item)
            }
        }
    }
    return WatchlistImport(additions, skipped, invalid)
}

internal data class WatchlistImportResult(val added: Int, val skipped: Int, val invalid: Int)

@Serializable
internal data class WatchlistBatchRequest(val items: List<AddWatchlistItemRequest>)

@Serializable
internal data class InvalidWatchlistItem(
    @SerialName("instrument_id") val instrumentId: String?,
    val error: String,
    val position: Int? = null,
)

@Serializable
internal data class WatchlistBatchResponse(
    val added: Int, val skipped: Int, val invalid: List<InvalidWatchlistItem>, val items: List<WatchlistItem>,
)

private fun retryAfterMillis(header: String?): Long {
    val value = header?.trim() ?: return 60_000L
    value.toLongOrNull()?.takeIf { it >= 0 }?.let {
        return it.coerceIn(1L, Long.MAX_VALUE / 1000) * 1000
    }
    return try {
        val deadline = ZonedDateTime.parse(value, DateTimeFormatter.RFC_1123_DATE_TIME).toInstant()
        (deadline.toEpochMilli() - Instant.now().toEpochMilli()).coerceAtLeast(1000L)
    } catch (_: DateTimeParseException) {
        60_000L
    }
}

private fun <T> Response<T>.importBody(): T {
    if (!isSuccessful) throw HttpException(this)
    return body() ?: throw DataUnavailableException("导入响应缺少标的信息。")
}

internal suspend fun StockApi.restoreWatchlist(
    text: String, store: StockStore, expected: AppSettings, mutex: Mutex,
    wait: suspend (Long) -> Unit = { delay(it) },
): WatchlistImportResult {
    val plan = withContext(Dispatchers.Default) { parseWatchlistImport(text) }
    val owner = Any()
    mutex.lock(owner)
    try {
        val removalAtStart = store.lastRemovalRevision()
        val pendingAtStart = store.pendingChanges().mapTo(mutableSetOf(), PendingWatchChange::revision)
        return mergeWatchlist(plan, checkSettings = { store.requireImportSettings(expected) }, save = { items ->
            store.addWatchlistItems(items, expected = expected, syncedRevisions = pendingAtStart)
        }, wait = { millis ->
            mutex.unlock(owner)
            wait(millis)
            mutex.lock(owner)
            if (store.lastRemovalRevision() != removalAtStart) {
                throw DataUnavailableException("等待期间自选已移除标的，请确认后重新导入。")
            }
            // The request loop checks the server binding again before retrying.
        })
    } finally {
        if (mutex.holdsLock(owner)) mutex.unlock(owner)
    }
}

internal suspend fun StockApi.mergeWatchlist(
    plan: WatchlistImport,
    checkSettings: suspend () -> Unit,
    save: suspend (List<Instrument>) -> Unit,
    wait: suspend (Long) -> Unit = { delay(it) },
): WatchlistImportResult {
    suspend fun <T> request(call: suspend () -> T): T {
        while (true) {
            checkSettings()
            try {
                return call()
            } catch (error: HttpException) {
                error.response()?.errorBody()?.close()
                if (error.code() != 429) throw error
                wait(retryAfterMillis(error.response()?.headers()?.get("Retry-After")))
            }
        }
    }

    var added = 0
    var skipped = plan.skipped
    var invalid = plan.invalid
    var legacy = false
    for (chunk in plan.items.chunked(200)) {
        if (!legacy) {
            val body = WatchlistBatchRequest(chunk.map { AddWatchlistItemRequest(it.id) })
            val result = try {
                request { importWatchlist(body).importBody() }
            } catch (error: HttpException) {
                if (error.code() != 404) throw error
                legacy = true
                null
            }
            if (result != null) {
                save(result.items.map(WatchlistItem::instrument))
                added += result.added
                skipped += result.skipped
                invalid += result.invalid.size
                continue
            }
        }
        for (entry in chunk) {
            val instrument = try {
                request { addWatchlistItem(AddWatchlistItemRequest(entry.id)).importBody().instrument }.also { added++ }
            } catch (error: HttpException) {
                when (error.code()) {
                    409 -> request { instrument(entry.id) }.also { skipped++ }
                    404, 422 -> { invalid++; continue }
                    else -> throw error
                }
            }
            save(listOf(instrument))
        }
    }
    return WatchlistImportResult(added, skipped, invalid)
}
