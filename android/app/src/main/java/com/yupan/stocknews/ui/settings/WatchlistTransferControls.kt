package com.yupan.stocknews.ui.settings

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.WatchlistImportResult
import com.yupan.stocknews.data.exportWatchlist
import com.yupan.stocknews.ui.attempt
import com.yupan.stocknews.ui.connectionError
import kotlinx.coroutines.launch

@Composable
internal fun WatchlistTransferControls(
    instruments: List<Instrument>?,
    demo: Boolean,
    connected: Boolean,
    onImport: suspend (String) -> WatchlistImportResult,
) {
    val context = LocalContext.current
    var dialog by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val canImport = !demo && connected
    instruments?.let { Text("当前自选 · ${it.size} 只") }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        TextButton(enabled = instruments != null, onClick = {
            val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            clipboard.setPrimaryClip(ClipData.newPlainText("股讯自选备份", exportWatchlist(instruments.orEmpty())))
            message = "已复制自选 JSON。"
        }) { Text("复制 JSON") }
        TextButton(enabled = instruments != null, onClick = {
            val send = Intent(Intent.ACTION_SEND).setType("text/plain")
                .putExtra(Intent.EXTRA_TEXT, exportWatchlist(instruments.orEmpty()))
            context.startActivity(Intent.createChooser(send, "分享自选备份"))
        }) { Text("分享备份") }
        TextButton(enabled = canImport, onClick = { dialog = true }) { Text("导入 JSON") }
    }
    if (!canImport) Text(if (demo) "演示模式仅可导出，连接真实服务器后可导入。" else "连接服务器后可导入。")
    message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }

    if (dialog && canImport) {
        var draft by remember { mutableStateOf("") }
        var busy by remember { mutableStateOf(false) }
        var error by remember { mutableStateOf<String?>(null) }
        val scope = rememberCoroutineScope()
        AlertDialog(
            onDismissRequest = { dialog = false },
            title = { Text("导入自选") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("粘贴版本 1 的备份。已有的标的会跳过。")
                    OutlinedTextField(value = draft, onValueChange = { draft = it; error = null },
                        modifier = Modifier.fillMaxWidth(), label = { Text("自选 JSON") },
                        enabled = !busy, minLines = 3, maxLines = 7)
                    error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                TextButton(enabled = !busy && draft.isNotBlank(), onClick = {
                    busy = true
                    scope.launch {
                        attempt { onImport(draft) }.onSuccess {
                            message = "已添加 ${it.added} 只，跳过 ${it.skipped} 只，无效 ${it.invalid} 只。"
                            dialog = false
                        }.onFailure { error = connectionError(it, "导入失败，请重试。") }
                        busy = false
                    }
                }) { Text(if (busy) "正在导入…" else "合并自选") }
            },
            dismissButton = { TextButton(onClick = { dialog = false }) { Text("取消") } },
        )
    }
}
