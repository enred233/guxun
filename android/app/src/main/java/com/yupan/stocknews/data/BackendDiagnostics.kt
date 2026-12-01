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

private val versionNumber = Regex("""v?\d+(?:\.\d+){0,2}(?:[-+][A-Za-z0-9-]+(?:\.\d+)*)?""")
private val providers = setOf("heuristic", "openai", "kimi", "codex")
// Model IDs may have a vendor prefix, version number or Ollama tag. Exclude URLs, hosts and free text.
private val modelId = Regex("""(?:[A-Za-z0-9_-]+/)?[A-Za-z][A-Za-z0-9_-]*(?:\.\d[A-Za-z0-9_-]*)*(?::[A-Za-z0-9_-]*[A-Za-z][A-Za-z0-9_-]*)?""")

internal fun ServerStatus.diagnosticSummary(appVersion: String): String? {
    val data = diagnostics
    if (data == null && legacyInfo == null) return null
    return buildList {
        fun flag(label: String, enabled: Boolean?) {
            enabled?.let { add("$label · " + if (it) "是" else "否") }
        }

        add("应用版本 · $appVersion")
        (data?.version ?: legacyInfo?.version)?.takeIf(versionNumber::matches)?.let { add("后端版本 · $it") }
        if (data == null) {
            legacyInfo?.scorer?.takeIf(providers::contains)?.let { add("评分器 · $it") }
            legacyInfo?.sources?.let { add(sourceHealthSummary(it.values)) }
        } else {
            with(data.scorer) {
                preferred?.takeIf(providers::contains)?.let { add("首选评分器 · $it") }
                active?.takeIf(providers::contains)?.let { add("当前评分器 · $it") }
                model?.takeIf { it.length <= 128 && !it.startsWith("sk-", ignoreCase = true) && modelId.matches(it) }
                    ?.let { add("配置模型 · $it") }
                flag("已配置 AI 密钥", apiKeyConfigured)
                flag("已配置 AI 服务地址", baseUrlConfigured)
            }
            flag("已配置访问令牌", data.tokenConfigured)
            with(data.sources) {
                flag("启用国内快讯", flashEnabled)
                flag("启用全球 RSS", regularEnabled)
                flag("启用社区订阅", communityEnabled)
                if (enabledNews != null || health.isNotEmpty()) add(newsSummary())
            }
            data.storage.unscored?.let { add("待评分新闻 · ${it} 条") }
        }
    }.joinToString("\n")
}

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
