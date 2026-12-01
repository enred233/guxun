package com.yupan.stocknews.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.decodeFromJsonElement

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

internal data class WatchlistImport(val newItems: List<BackupItem>, val skipped: Int, val invalid: Int)

internal fun parseWatchlistImport(text: String, existingIds: Collection<String>): WatchlistImport {
    val document = try {
        wireJson.parseToJsonElement(text) as? JsonObject
    } catch (_: SerializationException) {
        null
    } ?: throw DataUnavailableException("请输入有效的自选备份 JSON。")
    if (document["version"] != JsonPrimitive(1)) throw DataUnavailableException("仅支持版本 1 的自选备份。")
    val items = document["items"] as? JsonArray ?: throw DataUnavailableException("备份缺少 items 数组。")

    val seen = existingIds.toMutableSet()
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
