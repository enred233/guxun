package com.yupan.stocknews.ui.settings

import com.yupan.stocknews.data.ActiveServerConnection
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.normalizedServerBase
import com.yupan.stocknews.ui.news.HotSource

data class ConnectionUiState(
    val busy: Boolean = false,
    val title: String? = null,
    val details: List<String> = emptyList(),
    val error: Boolean = false,
    val needsLanPermission: Boolean = false,
    val demoSelected: Boolean = false,
    val active: ActiveServerConnection? = null,
    val unavailable: Boolean = false,
)

internal const val EXTERNAL_NETWORK_HINT = "在外网请打开 Tailscale"

internal fun needsServerSetup(defaultServerUrl: String, serverCandidates: String, manualServerUrl: String): Boolean =
    defaultServerUrl.isBlank() && serverCandidates.split(',').all(String::isBlank) && manualServerUrl.isBlank()

internal enum class HotConnectionStatus {
    SetupRequired,
    Connecting,
    DemoAvailable,
    Offline,
    Ready,
}

internal fun ConnectionUiState.hotConnectionStatus(
    settings: AppSettings,
    source: HotSource,
    needsServerSetup: Boolean = false,
): HotConnectionStatus {
    val hasServer = settings.serverUrl.isNotBlank()
    return when {
        settings.demoMode || (hasServer && source == HotSource.Live) -> HotConnectionStatus.Ready
        needsServerSetup && !hasServer -> HotConnectionStatus.SetupRequired
        !hasServer && busy -> HotConnectionStatus.Connecting
        unavailable -> if (hasServer) HotConnectionStatus.Offline else HotConnectionStatus.DemoAvailable
        hasServer -> HotConnectionStatus.Ready
        error -> HotConnectionStatus.Offline
        else -> HotConnectionStatus.Connecting
    }
}

internal fun ConnectionUiState.needsHotConnection(settings: AppSettings, source: HotSource): Boolean {
    if (settings.demoMode) return false
    if (active == null || source == HotSource.Cache || source == HotSource.Unavailable) return true
    val preferred = normalizedServerBase(settings.manualServerUrl) ?: return false
    return preferred != normalizedServerBase(active.address)
}
