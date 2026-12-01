package com.yupan.stocknews.ui.settings

import android.content.ClipData
import android.content.ClipboardManager
import android.os.Build
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.ServerDiagnostics
import com.yupan.stocknews.data.normalizedServerBase
import com.yupan.stocknews.ui.formatLocalDateTime

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ConnectionDiagnosticsScreen(
    configuredAddress: String,
    connection: ConnectionUiState,
    diagnostics: ServerDiagnostics?,
    onBack: () -> Unit,
    onRetry: () -> Unit,
) {
    val context = LocalContext.current
    val rows = connectionDiagnosticRows(configuredAddress, connection, diagnostics)
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("连接诊断") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                    }
                },
            )
        },
    ) { padding ->
        Column(
            modifier = Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Surface(
                modifier = Modifier.widthIn(max = 640.dp).fillMaxWidth(),
                color = MaterialTheme.colorScheme.surfaceContainerLow,
                shape = MaterialTheme.shapes.large,
            ) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    rows.forEach { (label, value) ->
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(
                                label,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Text(value, style = MaterialTheme.typography.bodyLarge)
                        }
                    }
                    if (connection.error) {
                        connection.title?.let {
                            Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                        }
                    }
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilledTonalButton(onClick = {
                            val clipboard = context.getSystemService(ClipboardManager::class.java)
                            clipboard?.setPrimaryClip(ClipData.newPlainText("股讯连接诊断", connectionDiagnosticText(rows)))
                            if (Build.VERSION.SDK_INT < 33) {
                                Toast.makeText(context, "已复制诊断信息", Toast.LENGTH_SHORT).show()
                            }
                        }) { Text("复制诊断信息") }
                        TextButton(onClick = onRetry, enabled = !connection.busy) { Text("重新检测") }
                    }
                }
            }
        }
    }
}

internal fun connectionDiagnosticRows(
    configuredAddress: String,
    connection: ConnectionUiState,
    diagnostics: ServerDiagnostics?,
): List<Pair<String, String>> = buildList {
    val active = connection.active
    val current = normalizedServerBase(active?.address ?: configuredAddress)?.toString()?.trimEnd('/')
    val lastAddress = diagnostics?.address?.let(::normalizedServerBase)?.toString()?.trimEnd('/')
    val status = when {
        connection.busy -> "正在检测"
        active != null -> "已连接 · ${active.channel.label}"
        connection.demoSelected -> "演示模式"
        else -> "未连接"
    }
    val latency = when {
        active != null && diagnostics?.address == active.address -> "${diagnostics.latencyMs} ms"
        active != null -> "${active.latencyMs} ms"
        diagnostics != null -> "${diagnostics.latencyMs} ms · 上次成功"
        else -> "暂无记录"
    }
    add("连接状态" to status)
    add("当前地址" to (current ?: "未配置"))
    add("健康检查延迟" to latency)
    if (lastAddress != null && lastAddress != current) {
        add("上次成功地址" to lastAddress)
    }
    add("上次成功时间" to (diagnostics?.lastSuccessAt?.let(::formatLocalDateTime) ?: "暂无记录"))
    add("后端评分器" to (diagnostics?.scorer?.takeIf(String::isNotBlank) ?: "暂无记录"))
    val lastIngest = diagnostics?.lastIngestAt?.takeIf(String::isNotBlank)?.let(::formatLocalDateTime)
    add("最近一次采集" to (lastIngest ?: "暂无记录"))
}

internal fun connectionDiagnosticText(rows: List<Pair<String, String>>): String =
    rows.joinToString(separator = "\n", prefix = "股讯连接诊断\n") { (label, value) -> "$label：$value" }
