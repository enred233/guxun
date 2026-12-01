package com.yupan.stocknews.data

import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

internal fun isQuoteMarketOpen(market: Market, now: Instant, quote: QuoteTiming?, session: MarketSession?): Boolean {
    val reported = session?.takeIf { it.market == market && !it.estimated }
    val sessionTime = reported?.asOf?.let(::instantOrNull)
    val received = quote?.receivedAtMillis?.let(Instant::ofEpochMilli) ?: now
    return if (sessionTime != null && (quote?.marketStatus == null || sessionTime >= received)) {
        MarketSchedule.isOpen(market, now, reported.status, sessionTime)
    } else {
        MarketSchedule.isOpen(market, now, quote?.marketStatus, received)
    }
}

internal object MarketSchedule {
    private val sessionDateFormat = DateTimeFormatter.ofPattern("MM-dd", Locale.ROOT)
    private val windows = mapOf(
        Market.A to listOf(
            TradingWindow("09:15", "09:30", SessionStatus.PRE),
            TradingWindow("09:30", "11:30", SessionStatus.OPEN),
            TradingWindow("13:00", "15:00", SessionStatus.OPEN),
        ),
        Market.HK to listOf(
            TradingWindow("09:00", "09:30", SessionStatus.PRE),
            TradingWindow("09:30", "12:00", SessionStatus.OPEN),
            TradingWindow("13:00", "16:00", SessionStatus.OPEN),
            TradingWindow("16:00", "16:10", SessionStatus.POST),
        ),
        Market.US to listOf(
            TradingWindow("04:00", "09:30", SessionStatus.PRE),
            TradingWindow("09:30", "16:00", SessionStatus.OPEN),
            TradingWindow("16:00", "20:00", SessionStatus.POST),
        ),
    )

    // The exceptions used by backend/app/markets.py come from scoring's event_study.py.
    private const val CALENDAR_YEAR = 2026
    private fun calendarDates(days: String) = days.split(' ').mapTo(mutableSetOf()) { LocalDate.parse("$CALENDAR_YEAR-$it") }
    private val holidays = mapOf(
        Market.A to calendarDates("01-01 01-02 02-16 02-17 02-18 02-19 02-20 02-23 04-06 05-01 05-04 05-05 " +
            "06-19 09-25 10-01 10-02 10-05 10-06 10-07"),
        Market.HK to calendarDates("01-01 02-17 02-18 02-19 04-03 04-06 04-07 05-01 05-25 06-19 07-01 10-01 10-19 12-25"),
        Market.US to calendarDates("01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25"),
    )
    private val earlyCloses = mapOf(
        Market.HK to calendarDates("02-16 12-24 12-31").associateWith { LocalTime.NOON },
        Market.US to calendarDates("11-27 12-24").associateWith { LocalTime.of(13, 0) },
    )

    fun quoteCutoff(market: Market, now: Instant, windowSeconds: Long, quote: QuoteTiming, session: MarketSession?): Instant? {
        val zone = ZoneId.of(market.timezone)
        val sessionHoliday = session?.takeIf { it.market == market && !it.estimated && it.status == SessionStatus.HOLIDAY }
            ?.asOf?.let(::instantOrNull)?.atZone(zone)?.toLocalDate()
        val quoteHoliday = if (quote.marketStatus == SessionStatus.HOLIDAY) {
            Instant.ofEpochMilli(quote.receivedAtMillis).atZone(zone).toLocalDate()
        } else null
        val today = now.atZone(zone).toLocalDate()
        var date = today
        var remaining = Duration.ofSeconds(windowSeconds)
        while (true) {
            if (isWeekday(date) && date !in holidays.getValue(market) && date != sessionHoliday && date != quoteHoliday) {
                // A past weekday may have been a holiday or a half day. Let the server's
                // stale flag stand until we can account for the full window locally.
                if (date != today && date.year != CALENDAR_YEAR) return null
                val earlyClose = earlyCloses[market]?.get(date)
                for (window in windows.getValue(market).asReversed()) {
                    if (window.status != SessionStatus.OPEN) continue
                    val opens = date.atTime(window.opensAt).atZone(zone).toInstant()
                    val end = minOf(window.closesAt, earlyClose ?: window.closesAt)
                    val closes = minOf(now, date.atTime(end).atZone(zone).toInstant())
                    if (closes <= opens) continue
                    val elapsed = Duration.between(opens, closes)
                    // At equality the cutoff can reach the preceding close across a break.
                    if (elapsed > remaining) return closes.minus(remaining)
                    remaining = remaining.minus(elapsed)
                }
            }
            date = date.minusDays(1)
        }
    }

    fun estimate(now: Instant = Instant.now()): List<MarketSession> = Market.entries.map { market ->
        MarketSession(market, regularStatus(market, now), market.timezone, now.toString(), estimated = true)
    }

    private fun regularStatus(market: Market, time: Instant): SessionStatus {
        val local = time.atZone(ZoneId.of(market.timezone))
        return if (!isWeekday(local.toLocalDate())) {
            SessionStatus.CLOSED
        } else {
            windows.getValue(market).firstOrNull { it.contains(local.toLocalTime()) }?.status ?: SessionStatus.CLOSED
        }
    }

    fun isWeekday(date: LocalDate): Boolean = date.dayOfWeek != DayOfWeek.SATURDAY && date.dayOfWeek != DayOfWeek.SUNDAY

    fun latestOpenedDate(market: Market, now: Instant, session: MarketSession?): LocalDate {
        val zone = ZoneId.of(market.timezone)
        val local = now.atZone(zone)
        val open = windows.getValue(market).first { it.status == SessionStatus.OPEN }.opensAt
        val holiday = session?.takeIf { it.market == market && !it.estimated && it.status == SessionStatus.HOLIDAY }
            ?.asOf?.let(::instantOrNull)?.atZone(zone)?.toLocalDate()
        var date = local.toLocalDate()
        if (local.toLocalTime() < open) date = date.minusDays(1)
        while (!isWeekday(date) || date == holiday) date = date.minusDays(1)
        return date
    }

    fun isTradingDay(market: Market, now: Instant, session: MarketSession?): Boolean {
        val zone = ZoneId.of(market.timezone)
        val date = now.atZone(zone).toLocalDate()
        // Before the open and after the close, an ordinary trading day also reports CLOSED.
        return isWeekday(date) && session?.market == market && !session.estimated &&
            session.status != SessionStatus.HOLIDAY && session.asOf?.let(::instantOrNull)?.atZone(zone)?.toLocalDate() == date
    }

    fun isOpen(market: Market, now: Instant, reported: SessionStatus?, observedAt: Instant): Boolean {
        val zone = ZoneId.of(market.timezone)
        fun scheduledStatus(time: Instant): SessionStatus {
            val local = time.atZone(zone)
            val date = local.toLocalDate()
            if (date in holidays.getValue(market)) return SessionStatus.HOLIDAY
            val earlyClose = earlyCloses[market]?.get(date)
            if (earlyClose != null && local.toLocalTime() >= earlyClose) return SessionStatus.CLOSED
            return regularStatus(market, time)
        }
        val regular = scheduledStatus(now)
        if (reported != null && observedAt.atZone(zone).toLocalDate() == now.atZone(zone).toLocalDate()) {
            if (reported == SessionStatus.HOLIDAY) return false
            if (scheduledStatus(observedAt) == regular) return reported == SessionStatus.OPEN
        }
        return regular == SessionStatus.OPEN
    }

    fun closedSessionLabel(history: PriceHistory, now: Instant = Instant.now()): String? {
        if (history.range != "1d") return null
        val market = marketForInstrument(history.instrumentId) ?: return null
        val zone = ZoneId.of(market.timezone)
        val localNow = now.atZone(zone)
        val sessionDate = history.points.mapNotNull { instantOrNull(it.t) }.maxOrNull()
            ?.atZone(zone)?.toLocalDate() ?: return null
        val today = localNow.toLocalDate()
        val lastTradingWindow = windows.getValue(market).last { it.status == SessionStatus.OPEN }
        val closed = sessionDate < today || (sessionDate == today && lastTradingWindow.hasEnded(localNow.toLocalTime()))
        return if (closed) "${sessionDate.format(sessionDateFormat)} 收盘" else null
    }

    private class TradingWindow(start: String, end: String, val status: SessionStatus) {
        val opensAt: LocalTime = LocalTime.parse(start)
        val closesAt: LocalTime = LocalTime.parse(end)

        fun contains(time: LocalTime): Boolean = time >= opensAt && time < closesAt

        fun hasEnded(time: LocalTime): Boolean = time >= closesAt
    }
}
