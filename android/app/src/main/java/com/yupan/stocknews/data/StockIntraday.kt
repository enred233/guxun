package com.yupan.stocknews.data

import java.time.DateTimeException
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.format.ResolverStyle
import java.util.Locale
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull

private val tencentMinuteTime =
    DateTimeFormatter.ofPattern("uuuuMMddHHmm", Locale.ROOT).withResolverStyle(ResolverStyle.STRICT)
private val tencentMinuteSeparator = Regex("\\s+")

internal fun parseTencentIntraday(raw: String, id: String, symbol: String, market: Market): PriceHistory? {
    val zone = ZoneId.of(market.timezone)
    val days = wireJson.decodeFromString<TencentIntradayResponse>(raw).data[symbol]?.data.orEmpty()
    return days.sortedByDescending { it.date }.firstNotNullOfOrNull { day ->
        val points = day.rows.mapNotNull { row ->
            val parts = row.trim().split(tencentMinuteSeparator, limit = 4)
            val price = parts.getOrNull(1)?.toDoubleOrNull().validPrice() ?: return@mapNotNull null
            val time = try {
                LocalDateTime.parse(day.date + parts.first(), tencentMinuteTime).atZone(zone).toInstant()
            } catch (_: DateTimeParseException) {
                return@mapNotNull null
            }
            PricePoint(time.toString(), price)
        }
        if (points.isEmpty()) null else PriceHistory(
            instrumentId = id,
            range = "1d",
            points = points.sortedBy { it.t },
            prevClose = day.previousClose?.toDoubleOrNull().validPrice(),
            currency = if (market == Market.HK) Currency.HKD else Currency.CNY,
        )
    }
}

internal fun parseYahooIntraday(raw: String, id: String): PriceHistory? {
    val chart = wireJson.parseToJsonElement(raw).jsonObject["chart"]?.jsonObject ?: return null
    val result = chart["result"]?.jsonArray?.firstOrNull()?.jsonObject ?: return null
    val times = result["timestamp"]?.jsonArray ?: return null
    val quotes = result["indicators"]?.jsonObject?.get("quote")?.jsonArray ?: return null
    val prices = quotes.firstOrNull()?.jsonObject?.get("close")?.jsonArray ?: return null
    val points = times.zip(prices).mapNotNull { (timestamp, price) ->
        val time = timestamp.jsonPrimitive.longOrNull ?: return@mapNotNull null
        val value = price.jsonPrimitive.doubleOrNull.validPrice() ?: return@mapNotNull null
        val instant = try {
            Instant.ofEpochSecond(time)
        } catch (_: DateTimeException) {
            return@mapNotNull null
        }
        PricePoint(instant.toString(), value)
    }
    return PriceHistory(id, "1d", points, currency = Currency.USD).latestTradingSession()
        .takeIf { it.points.isNotEmpty() }
}

internal fun PriceHistory.latestTradingSession(): PriceHistory {
    val market = marketForInstrument(instrumentId) ?: return this
    val zone = ZoneId.of(market.timezone)
    val datedPoints = points.mapNotNull { point ->
        if (point.p.validPrice() == null) return@mapNotNull null
        instantOrNull(point.t)?.let { point to it.atZone(zone) }
    }.sortedBy { it.second }
    val sessionDate = datedPoints.lastOrNull()?.second?.toLocalDate()
    val previousClose = datedPoints.lastOrNull { it.second.toLocalDate() != sessionDate }?.first?.p
    return copy(
        points = datedPoints.filter { it.second.toLocalDate() == sessionDate }.map { it.first },
        prevClose = previousClose ?: prevClose.validPrice(),
    )
}

@Serializable
private data class TencentIntradayResponse(val data: Map<String, TencentIntradayInstrument>)

@Serializable
private data class TencentIntradayInstrument(val data: List<TencentIntradayDay> = emptyList())

@Serializable
private data class TencentIntradayDay(
    val date: String,
    @SerialName("data") val rows: List<String> = emptyList(),
    @SerialName("prec") val previousClose: String? = null,
)
