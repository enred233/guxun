package com.yupan.stocknews.notifications

import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.RumorResolution
import com.yupan.stocknews.data.instantOrNull
import java.text.Normalizer
import java.time.Duration
import java.time.Instant
import java.time.LocalTime
import kotlinx.serialization.Serializable

internal data class ImpactReminderPreferences(
    val enabled: Boolean = false,
    val watchlistOnly: Boolean = true,
    val quietEnabled: Boolean = true,
    val quietStart: LocalTime = LocalTime.of(23, 0),
    val quietEnd: LocalTime = LocalTime.of(7, 0),
    val permissionRequested: Boolean = false,
    val morningEnabled: Boolean = false,
    val closeEnabled: Boolean = false,
) {
    val threshold get() = if (watchlistOnly) 75 else 85

    fun digestEnabled(kind: DigestKind) = when (kind) {
        DigestKind.MORNING -> morningEnabled
        DigestKind.CLOSE -> closeEnabled
    }

    fun isQuietAt(time: LocalTime): Boolean = quietEnabled && when {
        quietStart < quietEnd -> time >= quietStart && time < quietEnd
        quietStart > quietEnd -> time >= quietStart || time < quietEnd
        else -> false
    }
}

internal data class ReminderCopy(val title: String, val body: String)

internal val instrumentReminderInterval: Duration = Duration.ofHours(2)
private val globalReminderInterval = Duration.ofHours(1)
private const val hourlyNotificationLimit = 3

@Serializable
internal data class ReminderDelivery(
    val sentAtMillis: Long,
    val notificationCount: Int,
    val newsIds: Set<String>,
    val instrumentIds: Set<String>,
)

internal data class ReminderStory(val news: NewsItem, val instrumentIds: Set<String>)
internal data class ReminderBatch(val stories: List<ReminderStory>) {
    val primary get() = stories.first()
    fun delivery(now: Instant) = ReminderDelivery(
        sentAtMillis = now.toEpochMilli(),
        notificationCount = 1,
        newsIds = stories.mapTo(mutableSetOf()) { it.news.id },
        instrumentIds = stories.flatMapTo(mutableSetOf(), ReminderStory::instrumentIds),
    )
}

internal fun List<ReminderDelivery>.recentAt(now: Instant): List<ReminderDelivery> {
    val cutoff = now.minus(instrumentReminderInterval).toEpochMilli()
    return filter { it.sentAtMillis > cutoff }
}

private val punctuation = Regex("[\\p{P}\\p{Z}\\s]+")
internal fun NewsItem.eventKeys(): Set<String> = buildSet {
    add("id:$id")
    // Alternate primary reports can exchange places when the backend merges a cluster.
    (relatedSources.map { it.sourceUrl } + sourceUrl).filterNotNull().filter { it.isNotBlank() }
        .forEach { add("url:${it.substringBefore('#')}") }
    val normalized = Normalizer.normalize(title, Normalizer.Form.NFKC).lowercase().replace(punctuation, "")
    if (normalized.isNotEmpty()) add("title:${publishedAt.take(10)}:$normalized")
}

private fun eventGroups(items: List<NewsItem>): Map<String, Set<String>> {
    val groups = mutableMapOf<String, Set<String>>()
    for (news in items) {
        val keys = news.eventKeys()
        val linked = keys.flatMapTo(keys.toMutableSet()) { groups[it].orEmpty() }
        linked.forEach { groups[it] = linked }
    }
    return groups
}

internal data class ReminderSelection(val batch: ReminderBatch?, val seenKeys: Set<String>)

internal val NewsItem.alertResolution: RumorResolution?
    get() = when (alertReason) {
        "rumor_confirmed" -> RumorResolution.CONFIRMED
        "rumor_denied" -> RumorResolution.DENIED
        else -> null
    }

private fun Set<String>.forResolution(resolution: RumorResolution?) =
    if (resolution == null) this else mapTo(mutableSetOf()) { "${resolution.name}:$it" }

internal fun selectReminderBatch(
    items: List<NewsItem>,
    watchedIds: Set<String>,
    enabledAt: Instant,
    now: Instant,
    preferences: ImpactReminderPreferences,
    history: List<ReminderDelivery>,
    seenKeys: Set<String>,
    legacy: Boolean,
): ReminderSelection {
    val recent = history.recentAt(now)
    val groups = eventGroups(items)
    val delivered = seenKeys.toMutableSet()
    history.flatMap(ReminderDelivery::newsIds).forEach { delivered.add("id:$it") }
    // Remember newly linked reports even when every story in this poll was already delivered.
    for (keys in groups.values.distinct()) {
        for (phase in listOf(null, RumorResolution.CONFIRMED, RumorResolution.DENIED)) {
            val aliases = keys.forResolution(phase)
            if (aliases.any(delivered::contains)) delivered.addAll(aliases)
        }
    }
    val hourStart = now.minus(globalReminderInterval).toEpochMilli()
    val atHourlyLimit = recent.filter { it.sentAtMillis > hourStart }.sumOf(ReminderDelivery::notificationCount) >= hourlyNotificationLimit
    val coolingIds = recent.flatMapTo(mutableSetOf(), ReminderDelivery::instrumentIds)
    val cutoff = maxOf(enabledAt, now.minus(instrumentReminderInterval))
    val candidates = items.asSequence()
        .filter { !legacy || instantOrNull(it.publishedAt)?.let { time -> time > cutoff && time <= now } == true }
        .sortedWith(compareByDescending<NewsItem> { it.alertResolution != null }.thenByDescending { it.impactScore }
            .thenByDescending { it.publishedAt }.thenBy { it.id })
        .map { news ->
            val ids = news.instruments.mapTo(mutableSetOf()) { it.instrumentId }
            ReminderStory(news, if (preferences.watchlistOnly) ids.intersect(watchedIds) else ids)
        }
        .filter { story ->
            if (story.news.alertResolution != null) {
                !legacy && story.instrumentIds.any(watchedIds::contains)
            } else {
                !atHourlyLimit && story.news.impactScore >= preferences.threshold &&
                    (!preferences.watchlistOnly || story.instrumentIds.isNotEmpty()) && story.instrumentIds.none(coolingIds::contains)
            }
        }
        .filter { story ->
            val keys = groups.getValue("id:${story.news.id}")
            val phaseKeys = keys.forResolution(story.news.alertResolution)
            val fresh = phaseKeys.none(delivered::contains)
            delivered.addAll(phaseKeys)
            if (fresh) delivered.addAll(keys)
            fresh
        }
        .toList()
    return ReminderSelection(candidates.takeIf { it.isNotEmpty() }?.let(::ReminderBatch), delivered)
}

private val tradingTerms = Regex("买\\s*入|買\\s*入|卖\\s*出|賣\\s*出|\\b(?:buy|sell)\\b", RegexOption.IGNORE_CASE)
internal fun reminderHeadline(news: NewsItem, fallback: String): String =
    news.title.takeUnless { it.isBlank() || tradingTerms.containsMatchIn(it) } ?: fallback

private val sentenceBoundary = Regex("(?<=[。！？；!?;])|(?=\\R)")

internal fun reminderCopy(news: NewsItem, watchlist: Map<String, Instrument>): ReminderCopy {
    val matches = news.instruments.filter { it.instrumentId in watchlist }
    val reference = matches.ifEmpty { news.instruments }.maxByOrNull { it.relevance ?: 0.0 }
    val name = reference?.let {
        it.nameZh?.takeIf(String::isNotBlank) ?: watchlist[it.instrumentId]?.displayName ?: it.instrumentId
    }?.takeUnless(tradingTerms::containsMatchIn) ?: "市场动态"
    val prefix = if (news.unverified) "传闻 · " else ""
    val reason = if (tradingTerms.containsMatchIn(news.reason)) {
        news.reason.split(sentenceBoundary).filterNot(tradingTerms::containsMatchIn).joinToString("")
    } else {
        news.reason
    }
    return ReminderCopy(
        title = news.alertResolution?.let { "${it.label}：${reminderHeadline(news, name)}" } ?: "$prefix${news.signal.label} · $name",
        body = reason.trim().ifBlank { "打开查看事件影响与来源。" },
    )
}
