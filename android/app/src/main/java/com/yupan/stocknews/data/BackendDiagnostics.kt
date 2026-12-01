package com.yupan.stocknews.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.HttpException

@Serializable
internal data class BackendDiagnostics(
    val version: String? = null,
    @SerialName("uptime_seconds") val uptimeSeconds: Long? = null,
    @SerialName("token_configured") val tokenConfigured: Boolean? = null,
    val scorer: DiagnosticsScorer = DiagnosticsScorer(),
    val sources: DiagnosticsSources = DiagnosticsSources(),
    val storage: DiagnosticsStorage = DiagnosticsStorage(),
)

@Serializable
internal data class DiagnosticsScorer(
    @SerialName("preferred_provider") val preferred: String? = null,
    @SerialName("active_provider") val active: String? = null,
    val model: String? = null,
    @SerialName("api_key_configured") val apiKeyConfigured: Boolean? = null,
    @SerialName("base_url_configured") val baseUrlConfigured: Boolean? = null,
    @SerialName("cooldown_remaining_seconds") val cooldownSeconds: Long? = null,
    @SerialName("monthly_usage_usd") val usageUsd: Double? = null,
    @SerialName("monthly_budget_usd") val budgetUsd: Double? = null,
)

@Serializable
internal data class DiagnosticsSources(
    @SerialName("enable_cn_flash_feeds") val flashEnabled: Boolean? = null,
    @SerialName("enable_global_rss_feeds") val regularEnabled: Boolean? = null,
    @SerialName("enable_community_feeds") val communityEnabled: Boolean? = null,
    @SerialName("custom_rss_feeds") val customFeeds: List<DiagnosticsFeed> = emptyList(),
    @SerialName("enabled_news_sources") val enabledNews: List<String>? = null,
    @SerialName("disabled_news_sources") val disabledNews: List<String> = emptyList(),
    @SerialName("disabled_quote_providers") val disabledQuotes: List<String> = emptyList(),
    val health: Map<String, SourceHealth> = emptyMap(),
) {
    fun newsSummary(): String {
        val news = enabledNews?.map { health[it] ?: SourceHealth() }
            ?: health.filterKeys { sourceGroup(it) != SourceGroup.MARKET }.values
        return sourceHealthSummary(news)
    }
}

@Serializable
internal data class DiagnosticsFeed(val id: String? = null, val name: String? = null)

@Serializable
internal data class DiagnosticsStorage(
    @SerialName("db_size_bytes") val dbSizeBytes: Long? = null,
    @SerialName("wal_size_bytes") val walSizeBytes: Long? = null,
    @SerialName("shm_size_bytes") val shmSizeBytes: Long? = null,
    @SerialName("news_count") val newsCount: Long? = null,
    @SerialName("unscored_news_count") val unscored: Long? = null,
    @SerialName("watchlist_count") val watchlistCount: Long? = null,
)

internal data class ServerStatus(val diagnostics: BackendDiagnostics? = null, val legacyInfo: ServerInfo? = null)

internal suspend fun StockApi.fetchDiagnostics(): ServerStatus = try {
    ServerStatus(diagnostics = diagnostics())
} catch (error: HttpException) {
    if (error.code() != 404) throw error
    error.response()?.errorBody()?.close()
    val info = try {
        serverInfo()
    } catch (infoError: HttpException) {
        if (infoError.code() != 404) throw infoError
        infoError.response()?.errorBody()?.close()
        null
    }
    ServerStatus(legacyInfo = info)
}
