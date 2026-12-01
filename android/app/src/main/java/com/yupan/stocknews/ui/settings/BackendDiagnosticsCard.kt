package com.yupan.stocknews.ui.settings

import android.content.ClipData
import android.content.ClipboardManager
import android.os.Build
import android.widget.Toast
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.BuildConfig
import com.yupan.stocknews.data.ServerStatus
import com.yupan.stocknews.data.diagnosticSummary
import com.yupan.stocknews.ui.attempt
import com.yupan.stocknews.ui.connectionError
import java.util.Locale

@Composable
internal fun BackendDiagnosticsCard(load: suspend () -> ServerStatus) {
    val context = LocalContext.current
    var refresh by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    var snapshot by remember { mutableStateOf<ServerStatus?>(null) }
    val summary = remember(snapshot) { snapshot?.diagnosticSummary(BuildConfig.VERSION_NAME) }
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
            snapshot?.diagnostics?.let { data ->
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
            if (!loading && error == null && snapshot?.diagnostics == null) {
                Text("此服务器未提供详细诊断。")
                snapshot?.legacyInfo?.version?.let { Text("后端版本 $it") }
                snapshot?.legacyInfo?.scorer?.let { Text("评分器 · $it") }
            }
            error?.let { Text("刷新失败 · $it", color = MaterialTheme.colorScheme.error) }
            TextButton(enabled = summary != null, onClick = {
                val clipboard = context.getSystemService(ClipboardManager::class.java)
                if (summary != null && clipboard != null) {
                    clipboard.setPrimaryClip(ClipData.newPlainText("股讯诊断摘要", summary))
                    if (Build.VERSION.SDK_INT < 33) {
                        Toast.makeText(context, "已复制诊断摘要", Toast.LENGTH_SHORT).show()
                    }
                }
            }) { Text("复制诊断摘要") }
        }
    }
}
