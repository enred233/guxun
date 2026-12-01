package com.yupan.stocknews.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.BackendDiagnostics
import com.yupan.stocknews.data.ServerInfo
import com.yupan.stocknews.ui.attempt
import com.yupan.stocknews.ui.connectionError
import java.util.Locale

@Composable
internal fun BackendDiagnosticsCard(info: ServerInfo?, load: suspend () -> BackendDiagnostics?) {
    var refresh by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    var snapshot by remember { mutableStateOf<BackendDiagnostics?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(refresh) {
        loading = true
        error = null
        attempt { load() }
            .onSuccess { snapshot = it }
            .onFailure { error = connectionError(it) }
        loading = false
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("服务器运行状态", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                TextButton(onClick = { refresh++ }, enabled = !loading) { Text(if (loading) "刷新中…" else "刷新") }
            }
            snapshot?.let { data ->
                data.version?.let { Text("后端版本 $it") }
                with(data.scorer) {
                    preferred?.let { Text("首选评分器 · $it") }
                    active?.let { Text("当前评分器 · $it") }
                    model?.let { Text("配置模型 · $it") }
                    apiKeyConfigured?.let { Text("已配置 AI 密钥 · " + if (it) "是" else "否") }
                    val costs = listOfNotNull(
                        usageUsd?.let { "已用 " + String.format(Locale.ROOT, "%.2f USD", it) },
                        budgetUsd?.let { if (it == 0.0) "无预算上限" else "上限 " + String.format(Locale.ROOT, "%.2f USD", it) },
                    )
                    if (costs.isNotEmpty()) Text("本月 AI 费用 · " + costs.joinToString(" / "))
                }
                Text(data.sources.newsSummary())
                data.storage.unscored?.let { Text("待评分新闻 · ${it} 条") }
                data.tokenConfigured?.let { Text("已配置访问令牌 · " + if (it) "是" else "否") }
            }
            if (!loading && error == null && snapshot == null) {
                Text("此服务器未提供详细诊断。")
                info?.version?.let { Text("后端版本 $it") }
                info?.scorer?.let { Text("评分器 · $it") }
            }
            error?.let { Text("刷新失败 · $it", color = MaterialTheme.colorScheme.error) }
        }
    }
}
