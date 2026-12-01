package com.yupan.stocknews.data

import android.content.res.AssetManager
import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json

internal class DemoData(private val assets: AssetManager, now: Instant = Instant.now()) {
    private val anchor = Instant.parse("2026-11-24T16:00:00Z")
    private val newsShift = Duration.between(anchor, now)
    private val tradingDayShift = tradingDayShift(now)

    val instruments: List<Instrument> by lazy {
        read("instruments", InstrumentListResponse.serializer()).items
    }

    val initialWatchlist: List<Instrument> by lazy {
        val ids = listOf("600519.SH", "00700.HK", "NVDA.US", "000001.SZ")
        ids.mapNotNull { id -> instruments.find { it.id == id } }
    }

    val news: List<NewsItem> by lazy {
        val response = read("news", NewsListResponse.serializer())
        response.items.map { item ->
            item.copy(publishedAt = shift(item.publishedAt, newsShift))
        }
    }

    val quotes: QuoteListResponse by lazy {
        val snapshot = read("quotes", QuoteListResponse.serializer())
        snapshot.copy(
            asOf = shift(snapshot.asOf, tradingDayShift),
            items = snapshot.items.map { it.copy(asOf = shift(it.asOf, tradingDayShift)) },
        )
    }

    private val histories: Map<Pair<String, String>, PriceHistory> by lazy {
        read("history", ListSerializer(PriceHistory.serializer())).associateBy { it.instrumentId to it.range }
    }

    fun history(id: String, range: String): PriceHistory? =
        histories[id to range]?.let { history ->
            history.copy(points = history.points.map { it.copy(t = shift(it.t, tradingDayShift)) })
        }

    val marketStatus: List<MarketSession> by lazy {
        val response = read("market-status", MarketStatusResponse.serializer())
        response.markets.map { market ->
            market.copy(asOf = market.asOf?.let { shift(it, tradingDayShift) })
        }
    }

    private fun shift(value: String, duration: Duration): String =
        Instant.parse(value).plus(duration).toString()

    private fun tradingDayShift(now: Instant): Duration {
        val replay = anchor.atOffset(ZoneOffset.UTC)
        val current = now.atOffset(ZoneOffset.UTC)
        var day = current.toLocalDate()
        if (current.toLocalTime() < replay.toLocalTime()) day = day.minusDays(1)
        if (day.dayOfWeek == DayOfWeek.SATURDAY) day = day.minusDays(1)
        if (day.dayOfWeek == DayOfWeek.SUNDAY) day = day.minusDays(2)
        return Duration.ofDays(ChronoUnit.DAYS.between(replay.toLocalDate(), day))
    }

    private fun <T> read(name: String, deserializer: DeserializationStrategy<T>): T =
        assets.open("demo/$name.json").bufferedReader().use { Json.decodeFromString(deserializer, it.readText()) }
}
