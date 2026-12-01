package com.yupan.stocknews.notifications

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.ui.settings.ChoiceRow
import com.yupan.stocknews.ui.settings.PreferenceSwitch
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.launch

internal class ImpactReminderState(
    val preferences: ImpactReminderPreferences?,
    val allowed: Boolean,
    val setEnabled: (Boolean) -> Unit,
    val setDigestEnabled: (DigestKind, Boolean) -> Unit,
    val setWatchlistOnly: (Boolean) -> Unit,
    val setQuietEnabled: (Boolean) -> Unit,
)

@Composable
internal fun rememberImpactReminderState(): ImpactReminderState {
    val context = LocalContext.current
    val store = remember(context) { ImpactReminderStore(context) }
    val scope = rememberCoroutineScope()
    val preferences by store.preferences.collectAsStateWithLifecycle(initialValue = null)
    var allowed by remember(context) { mutableStateOf(ImpactNotifications.canPost(context)) }
    val permissionRequest = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        allowed = ImpactNotifications.canPost(context)
    }
    LifecycleResumeEffect(context) {
        allowed = ImpactNotifications.canPost(context)
        onPauseOrDispose { }
    }
    val enabled = preferences?.enabled
    LaunchedEffect(enabled, allowed) {
        if (enabled != null) {
            val active = store.updateAvailability(allowed)
            ImpactNotifications.schedule(context, active)
        }
    }
    for (kind in DigestKind.entries) {
        val selected = preferences?.digestEnabled(kind)
        LaunchedEffect(kind, selected, allowed) {
            if (selected != null) DigestWorker.schedule(context, kind, selected && allowed)
        }
    }

    suspend fun requestIfEnabled(value: Boolean) {
        if (!value || ImpactNotifications.canPost(context)) return
        val canRequest = Build.VERSION.SDK_INT >= 33 && !ImpactNotifications.hasRuntimePermission(context) &&
            (preferences?.permissionRequested != true ||
                context.activity()?.shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS) == true)
        if (canRequest) {
            store.markPermissionRequested()
            permissionRequest.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            val intent = if (ImpactNotifications.channelBlocked(context)) {
                Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_CHANNEL_ID, ImpactNotifications.channelId)
            } else {
                Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
            }
            context.startActivity(intent.putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
        }
    }

    return ImpactReminderState(
        preferences = preferences,
        allowed = allowed,
        setEnabled = { value ->
            scope.launch {
                store.setEnabled(value)
                requestIfEnabled(value)
            }
        },
        setDigestEnabled = { kind, value ->
            scope.launch {
                store.setDigestEnabled(kind, value)
                requestIfEnabled(value)
            }
        },
        setWatchlistOnly = { value -> scope.launch { store.setWatchlistOnly(value) } },
        setQuietEnabled = { value -> scope.launch { store.setQuietEnabled(value) } },
    )
}

private val timeLabel = DateTimeFormatter.ofPattern("HH:mm")

@Composable
internal fun ImpactReminderSettings(state: ImpactReminderState) {
    val preferences = state.preferences ?: return
    val active = preferences.enabled && state.allowed
    PreferenceSwitch("重要消息提醒", "每 15 分钟检查一次，有多条时合并提醒", active, state.setEnabled)
    if (active) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        ChoiceRow("仅自选股相关新闻（≥75）", preferences.watchlistOnly) { state.setWatchlistOnly(true) }
        ChoiceRow("全部高影响新闻（≥85）", !preferences.watchlistOnly) { state.setWatchlistOnly(false) }
        PreferenceSwitch(
            "夜间静默",
            "设备时间 ${preferences.quietStart.format(timeLabel)}–${preferences.quietEnd.format(timeLabel)}",
            preferences.quietEnabled, state.setQuietEnabled,
        )
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    for (kind in DigestKind.entries) {
        PreferenceSwitch(
            "${kind.label}（${kind.time.format(timeLabel)}）", "A 股交易日 · 北京时间",
            preferences.digestEnabled(kind) && state.allowed,
            onChange = { state.setDigestEnabled(kind, it) },
        )
    }
}

private tailrec fun Context.activity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.activity()
    else -> null
}
