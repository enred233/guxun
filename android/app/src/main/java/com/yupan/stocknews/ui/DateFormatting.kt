package com.yupan.stocknews.ui

import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.util.Locale

private val localDateTime = DateTimeFormatter.ofPattern("yyyy年M月d日 HH:mm", Locale.SIMPLIFIED_CHINESE)
private val localClock = DateTimeFormatter.ofPattern("HH:mm", Locale.SIMPLIFIED_CHINESE)
private val localDate = DateTimeFormatter.ofPattern("M月d日", Locale.SIMPLIFIED_CHINESE)

fun parseTimestamp(value: String): Instant? = try {
    OffsetDateTime.parse(value).toInstant()
} catch (_: DateTimeParseException) {
    null
}

fun formatRelativeTime(value: String, now: Instant = Instant.now()): String {
    val timestamp = parseTimestamp(value) ?: return "时间未知"
    val age = Duration.between(timestamp, now)
    return when {
        age.toMinutes() < 1 -> "刚刚"
        age.toHours() < 1 -> "${age.toMinutes()}分钟前"
        age.toDays() < 1 -> "${age.toHours()}小时前"
        age.toDays() < 7 -> "${age.toDays()}天前"
        else -> localDate.withZone(ZoneId.systemDefault()).format(timestamp)
    }
}

fun formatLocalDateTime(value: String): String =
    parseTimestamp(value)?.let(::formatLocalDateTime) ?: "时间未知"

internal fun formatLocalDateTime(value: Instant): String =
    localDateTime.withZone(ZoneId.systemDefault()).format(value)

fun formatLocalClock(value: Instant): String =
    localClock.withZone(ZoneId.systemDefault()).format(value)
