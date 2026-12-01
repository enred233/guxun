package com.yupan.stocknews.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class SourceHealth(
    @SerialName("last_success_at") val lastSuccessAt: String? = null,
    @SerialName("error_count") val errorCount: Int? = null,
    val status: String? = null,
    @SerialName("consecutive_failures") val consecutiveFailures: Int? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("cooldown_until") val cooldownUntil: String? = null,
) {
    internal val state: SourceState get() = when (status) {
        "ok" -> SourceState.OK
        "degraded" -> SourceState.DEGRADED
        "down" -> SourceState.DOWN
        "cooling" -> SourceState.COOLING
        else -> SourceState.UNKNOWN
    }
}

internal enum class SourceState(val label: String) {
    OK("正常"), DEGRADED("降级"), DOWN("不可用"), COOLING("冷却中"), UNKNOWN("状态未知"),
}

internal enum class SourceGroup(val label: String) {
    FLASH("快讯"), NEWS("新闻"), COMMUNITY("社区"), MARKET("行情"),
}

// server-info keys are collector names. The API has no group field.
internal fun sourceGroup(name: String): SourceGroup {
    val key = name.lowercase()
    return when {
        "快讯" in key || "电报" in key -> SourceGroup.FLASH
        "社区" in key || key.startsWith("reddit") || key.startsWith("v2ex") ||
            key.startsWith("hacker news") || key.startsWith("elite trader") -> SourceGroup.COMMUNITY
        key.startsWith("instruments_") || key.startsWith("calendar:") || key.endsWith("_quotes") ||
            key.endsWith("_history") || key.endsWith("_daily_closes") || "行情" in key -> SourceGroup.MARKET
        else -> SourceGroup.NEWS
    }
}

internal fun sourceHealthSummary(sources: Collection<SourceHealth>): String {
    if (sources.isEmpty()) return "暂无数据源状态"
    val counts = sources.groupingBy { it.state }.eachCount()
    fun count(state: SourceState) = counts.getOrDefault(state, 0)
    val unknown = count(SourceState.UNKNOWN)
    if (unknown == sources.size) return "数据源 $unknown 状态未知"
    val unavailable = count(SourceState.DOWN) + count(SourceState.COOLING)
    val known = "数据源 ${count(SourceState.OK)} 正常 · ${count(SourceState.DEGRADED)} 降级 · $unavailable 不可用"
    return if (unknown > 0) "$known · $unknown 状态未知" else known
}
