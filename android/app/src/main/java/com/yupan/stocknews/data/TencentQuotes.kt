package com.yupan.stocknews.data

import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.format.ResolverStyle
import java.util.Locale

object TencentQuotes {
    private val mainlandCode = Regex("[0-9]{6}")
    private val hongKongCode = Regex("[0-9]{5}")
    private val unitedStatesCode = Regex("[A-Z0-9]+(?:[.-][A-Z0-9]+)*")
    private val quoteLine = Regex("""v_(\w[\w.-]*)="([^"\r\n]*)";?""")
    private val mainlandTime = timestampFormat("uuuuMMddHHmmss")
    private val hongKongTime = timestampFormat("uuuu/M/d HH:mm:ss")
    private val unitedStatesTime = timestampFormat("uuuu-M-d HH:mm:ss")
    internal val charset = charset("GBK")

    fun symbolFor(instrumentId: String): String? {
        val id = instrumentId.trim().uppercase(Locale.ROOT)
        val code = id.substringBeforeLast('.', missingDelimiterValue = "")
        return when (val exchange = id.substringAfterLast('.')) {
            "SH", "SZ", "BJ" -> if (mainlandCode.matches(code)) exchange.lowercase(Locale.ROOT) + code else null
            "HK" -> if (code == "HSI" || hongKongCode.matches(code)) "hk$code" else null
            "US" -> if (unitedStatesCode.matches(code)) "us$code" else null
            else -> null
        }
    }

    data class Entry(val quote: Quote, val stats: QuoteSessionStats)

    fun parse(text: String, instrumentIds: List<String>): List<Entry> {
        val idsBySymbol = instrumentIds.mapNotNull { id ->
            symbolFor(id)?.lowercase(Locale.ROOT)?.let { it to id }
        }.toMap()
        return quoteLine.findAll(text).mapNotNull { result ->
            val id = idsBySymbol[result.groupValues[1].lowercase(Locale.ROOT)] ?: return@mapNotNull null
            parseQuote(id, result.groupValues[2].split('~'))
        }.toList()
    }

    private fun parseQuote(id: String, fields: List<String>): Entry? {
        val market = marketForInstrument(id) ?: return null
        val (format, currency) = when (market) {
            Market.A -> mainlandTime to Currency.CNY
            Market.HK -> hongKongTime to Currency.HKD
            Market.US -> unitedStatesTime to Currency.USD
        }
        val timestamp = fields.getOrNull(30)?.trim()?.takeIf(String::isNotEmpty) ?: return null
        val asOf = try {
            LocalDateTime.parse(timestamp, format).atZone(ZoneId.of(market.timezone)).toInstant().toString()
        } catch (_: DateTimeParseException) {
            return null
        }

        fun number(index: Int): Double? = fields.getOrNull(index)?.toDoubleOrNull()?.takeIf(Double::isFinite)
        fun price(index: Int): Double? = number(index)?.takeIf { it > 0 }

        val last = price(3) ?: return null
        val prevClose = price(4)
        val change = number(31) ?: prevClose?.let { last - it }
        val changePct = number(32) ?: prevClose?.let { (last / it - 1) * 100 }
        val volume = number(36)?.times(if (market == Market.A) 100 else 1)
        val turnover = if (market == Market.A) {
            // Field 35 is price/lots/turnover in yuan; field 37 is in ten thousands of yuan.
            fields.getOrNull(35)?.split('/')?.getOrNull(2)?.toDoubleOrNull()
                ?.takeIf(Double::isFinite) ?: number(37)?.times(10_000)
        } else {
            number(37)
        }
        return Entry(
            Quote(
                instrumentId = id,
                currency = currency,
                asOf = asOf,
                delaySeconds = market.quoteDelaySeconds,
                last = last,
                change = change,
                changePct = changePct,
                volume = volume,
                turnover = turnover,
                prevClose = prevClose,
            ),
            QuoteSessionStats(open = price(5), high = price(33), low = price(34)),
        )
    }

    private fun timestampFormat(pattern: String): DateTimeFormatter =
        DateTimeFormatter.ofPattern(pattern, Locale.ROOT).withResolverStyle(ResolverStyle.STRICT)
}

internal fun Quote.sessionStatsWith(fallback: TencentQuotes.Entry?): QuoteSessionStats {
    val current = sessionStats
    if (fallback == null || fallback.quote.instrumentId != instrumentId) return current
    val market = marketForInstrument(instrumentId) ?: return current
    val zone = ZoneId.of(market.timezone)
    val quoteDay = instantOrNull(asOf)?.atZone(zone)?.toLocalDate() ?: return current
    val fallbackDay = instantOrNull(fallback.quote.asOf)?.atZone(zone)?.toLocalDate()
    if (fallbackDay != quoteDay) return current
    return QuoteSessionStats(
        current.open ?: fallback.stats.open,
        current.high ?: fallback.stats.high,
        current.low ?: fallback.stats.low,
    )
}

internal fun marketForInstrument(instrumentId: String): Market? =
    when (instrumentId.substringAfterLast('.').uppercase(Locale.ROOT)) {
        "SH", "SZ", "BJ" -> Market.A
        "HK" -> Market.HK
        "US" -> Market.US
        else -> null
    }
