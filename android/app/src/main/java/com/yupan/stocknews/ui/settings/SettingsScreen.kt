package com.yupan.stocknews.ui.settings

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LargeTopAppBar
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.BuildConfig
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.ServerInfo
import com.yupan.stocknews.data.ThemeMode
import com.yupan.stocknews.ui.LoadingBlock
import com.yupan.stocknews.ui.news.NewsGlyph
import com.yupan.stocknews.ui.news.NewsSymbol
import com.yupan.stocknews.ui.theme.StockNewsTheme
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    settings: AppSettings,
    connection: ConnectionUiState,
    onSave: (String, String?) -> Unit,
    onReconnect: () -> Unit,
    onTest: (String, String?) -> Unit,
    onRequestLanAccess: () -> Unit,
    onDemoChange: (Boolean) -> Unit,
    onColorChange: (Boolean) -> Unit,
    onThemeChange: (ThemeMode) -> Unit,
    onDynamicColorChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
    reminderSettings: (@Composable ColumnScope.() -> Unit)? = null,
    onShowSignalGuide: () -> Unit = {},
    onOpenDiagnostics: () -> Unit = {},
    onOpenBookmarks: () -> Unit = {},
    serverInfo: ServerInfo? = null,
    liveDiagnostics: (@Composable () -> Unit)? = null,
    watchlistTransfer: (@Composable () -> Unit)? = null,
) {
    var address by rememberSaveable(settings.manualServerUrl, settings.serverConfigRevision) {
        mutableStateOf(settings.manualServerUrl)
    }
    var tokenField by remember(settings.serverConfigRevision, settings.credential) { mutableStateOf<TextFieldState?>(null) }
    val replacementToken = accessTokenReplacement(tokenField?.text)
    val scrollBehavior = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    val titleScale = LocalDensity.current.fontScale.coerceAtLeast(1f)
    val changed = address.trim() != settings.manualServerUrl || replacementToken != null
    val testAddress = address.trim().ifBlank {
        if (replacementToken == null && settings.manualServerUrl.isBlank()) settings.serverUrl else ""
    }
    Scaffold(
        modifier = modifier.nestedScroll(scrollBehavior.nestedScrollConnection),
        topBar = {
            LargeTopAppBar(
                title = { Text("我的", style = MaterialTheme.typography.titleMedium) },
                collapsedHeight = 50.dp + 32.dp * (titleScale - 1f),
                expandedHeight = 82.dp + 46.dp * (titleScale - 1f),
                scrollBehavior = scrollBehavior,
            )
        },
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).imePadding().verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp).padding(top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Surface(
                onClick = onOpenBookmarks,
                modifier = Modifier.widthIn(max = 640.dp).fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surfaceContainer,
            ) {
                Row(
                    modifier = Modifier.padding(16.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    NewsGlyph(NewsSymbol.Bookmark, Modifier.size(24.dp))
                    Text("收藏", style = MaterialTheme.typography.titleMedium)
                }
            }
            Surface(
                onClick = onShowSignalGuide,
                modifier = Modifier.widthIn(max = 640.dp).fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surfaceContainer,
                contentColor = MaterialTheme.colorScheme.onSurface,
            ) {
                Row(
                    modifier = Modifier.padding(16.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    NewsGlyph(NewsSymbol.Help, Modifier.size(24.dp))
                    Text("怎么看信号", style = MaterialTheme.typography.titleMedium)
                }
            }

            SettingsSection("服务器") {
                ActiveConnection(connection)
                liveDiagnostics?.invoke()
                TextButton(onClick = onOpenDiagnostics) { Text("连接诊断") }
                if (connection.needsLanPermission) {
                    Text(
                        "要连接同一 Wi-Fi 下的服务器，请允许局域网访问。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    FilledTonalButton(onClick = onRequestLanAccess) { Text("允许局域网访问") }
                }
                ServerAddressField(
                    address = address,
                    onAddressChange = { address = it },
                    placeholder = if (needsServerSetup(BuildConfig.DEFAULT_SERVER_URL, BuildConfig.SERVER_CANDIDATES, "")) {
                        SERVER_ADDRESS_EXAMPLE
                    } else {
                        "留空时使用候选地址"
                    },
                )
                val editingToken = tokenField
                val tokenConfigured = settings.credential != null
                if (editingToken == null) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            accessTokenStatus(tokenConfigured),
                            modifier = Modifier.weight(1f),
                            style = MaterialTheme.typography.bodyMedium,
                        )
                        TextButton(
                            onClick = {
                                if (address.isBlank() && settings.manualServerUrl.isBlank()) {
                                    address = settings.credential?.base?.toString()?.trimEnd('/') ?: settings.serverUrl
                                }
                                tokenField = TextFieldState()
                            },
                            enabled = !connection.busy,
                        ) { Text(if (tokenConfigured) "更换" else "设置") }
                    }
                } else {
                    ServerTokenField(state = editingToken, enabled = !connection.busy)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { tokenField = null }, enabled = !connection.busy) { Text("取消") }
                        if (tokenConfigured) {
                            TextButton(
                                onClick = { onSave(address.trim(), "") },
                                enabled = !connection.busy,
                            ) { Text("清除令牌") }
                        }
                    }
                }
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically) {
                    FilledTonalButton(
                        onClick = {
                            if (replacementToken != null) onSave(address.trim(), replacementToken) else onReconnect()
                        },
                        enabled = !connection.busy && (!changed || replacementToken != null),
                    ) {
                        Text("重新连接")
                    }
                    TextButton(
                        onClick = { onTest(testAddress, replacementToken) },
                        enabled = !connection.busy && testAddress.isNotBlank(),
                    ) {
                        Text("测试连接")
                    }
                    if (connection.busy) LoadingBlock(Modifier.width(40.dp).height(12.dp))
                }
                if (changed) {
                    Button(onClick = { onSave(address.trim(), replacementToken) }, enabled = !connection.busy) {
                        Text("保存服务器")
                    }
                }
                ConnectionFeedback(connection)
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                PreferenceSwitch(
                    "演示数据", "用内置样例体验新闻与行情", settings.demoMode, onDemoChange,
                    enabled = !connection.busy,
                )
            }

            if (watchlistTransfer != null) {
                SettingsSection("自选备份") { watchlistTransfer() }
            }

            if (reminderSettings != null) {
                SettingsSection("高影响提醒", content = reminderSettings)
            }

            SettingsSection("显示") {
                Text("涨跌颜色", style = MaterialTheme.typography.labelLarge)
                ChoiceRow("红涨绿跌", settings.redUp) { onColorChange(true) }
                ChoiceRow("绿涨红跌", !settings.redUp) { onColorChange(false) }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                Text("主题", style = MaterialTheme.typography.labelLarge)
                ThemeMode.entries.forEach { mode ->
                    ChoiceRow(mode.label, settings.theme == mode) { onThemeChange(mode) }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                PreferenceSwitch("动态取色", "Android 12 及以上可跟随系统色彩", settings.dynamicColor, onDynamicColorChange)
            }

            SettingsSection("关于股讯") {
                Text("版本 ${BuildConfig.VERSION_NAME}", style = MaterialTheme.typography.labelLarge)
                Text("数据来源", style = MaterialTheme.typography.labelLarge)
                Text(
                    "东方财富、腾讯行情、Finnhub、财联社、新浪财经、雅虎财经等公开来源。",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                )
                val updates = serverInfo?.updateDescriptions().orEmpty()
                if (serverInfo != null) {
                    Text("数据更新", style = MaterialTheme.typography.labelLarge)
                    updates.forEach {
                        Text(it, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
                    }
                    SourceHealthSection(serverInfo.sources.orEmpty())
                }
                Text("评分算法", style = MaterialTheme.typography.labelLarge)
                Text(
                    "根据消息与标的的相关性、预期影响和来源可信度生成影响分及方向。",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                )
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                Text("免责声明", style = MaterialTheme.typography.labelLarge)
                Text(
                    "信息仅供参考，不构成投资建议。传闻未经证实。投资有风险，盈亏自负。",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }
    }
}

internal fun ServerInfo.updateDescriptions(): List<String> = buildList {
    val groups = mapOf("fast" to "快讯", "regular" to "常规", "community" to "社区", "custom" to "自定义订阅")
    val intervals = ingestIntervals.orEmpty().filterValues { it > 0 }.map { (group, seconds) ->
        val duration = if (seconds % 60 == 0) "${seconds / 60} 分钟" else "$seconds 秒"
        "${groups[group] ?: group}每 $duration"
    }
    if (intervals.isNotEmpty()) add("新闻采集 · ${intervals.joinToString(" · ")}")
    val labels = mapOf("openai" to "OpenAI", "kimi" to "Kimi", "codex" to "Codex", "heuristic" to "规则")
    val counts = scorerCounts6h.orEmpty().filter { (source, count) -> source in labels && count >= 0 }
    val total = counts.values.sumOf { it.toLong() }
    if (total > 0) {
        val shares = labels.keys.filter(counts::containsKey).map { source ->
            "${labels[source]} ${(counts.getValue(source) * 100.0 / total).roundToInt()}%"
        }
        add("近 6 小时评分 · ${shares.joinToString(" · ")}")
    } else if (counts.isNotEmpty()) {
        add("近 6 小时暂无评分")
    }
}

internal fun accessTokenStatus(configured: Boolean): String =
    if (configured) "访问令牌：已设置" else "访问令牌：未设置"

internal fun accessTokenReplacement(draft: CharSequence?): String? =
    draft?.toString()?.trim()?.takeIf { it.isNotEmpty() }

@Composable
private fun ActiveConnection(connection: ConnectionUiState) {
    val active = connection.active ?: return
    val colors = MaterialTheme.colorScheme
    Surface(
        color = colors.secondaryContainer,
        contentColor = colors.onSecondaryContainer,
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(Modifier.size(7.dp).background(colors.primary, CircleShape))
                Text(
                    "已连接 · ${active.channel.label}",
                    style = MaterialTheme.typography.labelLarge,
                    modifier = Modifier.weight(1f),
                )
                Text("${active.latencyMs} ms", style = MaterialTheme.typography.labelMedium)
            }
            Text(active.address, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
private fun SettingsSection(title: String, content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.widthIn(max = 640.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            title,
            modifier = Modifier.padding(start = 4.dp),
            color = MaterialTheme.colorScheme.primary,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        Surface(
            color = MaterialTheme.colorScheme.surfaceContainerLow,
            shape = RoundedCornerShape(16.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(
                Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                content = content,
            )
        }
    }
}

@Composable
internal fun PreferenceSwitch(
    label: String,
    description: String,
    checked: Boolean,
    onChange: (Boolean) -> Unit,
    enabled: Boolean = true,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(label, style = MaterialTheme.typography.bodyMedium)
            Text(description, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
        }
        Switch(
            checked = checked,
            onCheckedChange = onChange,
            enabled = enabled,
            modifier = Modifier.semantics { contentDescription = label },
        )
    }
}

@Composable
internal fun ChoiceRow(label: String, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().selectable(selected, role = Role.RadioButton, onClick = onClick)
            .padding(vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected, onClick = null)
        Text(label, style = MaterialTheme.typography.bodyMedium)
    }
}

@Preview(name = "设置 · 浅色", showBackground = true)
@Preview(name = "设置 · 深色", showBackground = true, uiMode = android.content.res.Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun SettingsPreview() {
    StockNewsTheme(dynamicColor = false) {
        SettingsScreen(AppSettings(demoMode = true), ConnectionUiState(), { _, _ -> }, {}, { _, _ -> }, {}, {}, {}, {}, {})
    }
}
