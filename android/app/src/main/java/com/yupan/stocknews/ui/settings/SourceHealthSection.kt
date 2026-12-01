package com.yupan.stocknews.ui.settings

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.SourceGroup
import com.yupan.stocknews.data.SourceHealth
import com.yupan.stocknews.data.SourceState
import com.yupan.stocknews.data.sourceGroup
import com.yupan.stocknews.data.sourceHealthSummary
import com.yupan.stocknews.ui.formatRelativeTime

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SourceHealthSection(sources: Map<String, SourceHealth>) {
    val summary = remember(sources) { sourceHealthSummary(sources.values) }
    if (sources.isEmpty()) {
        Text(summary, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        return
    }
    var expanded by rememberSaveable { mutableStateOf(false) }
    TextButton(onClick = { expanded = true }) { Text(summary) }
    if (expanded) {
        val groups = remember(sources) { sources.entries.sortedBy { it.key }.groupBy { sourceGroup(it.key) } }
        ModalBottomSheet(onDismissRequest = { expanded = false }) {
            LazyColumn(
                Modifier.fillMaxWidth(),
                contentPadding = PaddingValues(start = 24.dp, end = 24.dp, bottom = 24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                item { Text("数据源状态", style = MaterialTheme.typography.headlineSmall, modifier = Modifier.semantics { heading() }) }
                for (group in SourceGroup.entries) {
                    val entries = groups[group] ?: continue
                    item {
                        Text(group.label, Modifier.padding(top = 8.dp).semantics { heading() }, style = MaterialTheme.typography.titleMedium)
                    }
                    items(entries, key = { it.key }) { (name, health) ->
                        val state = health.state
                        val colors = MaterialTheme.colorScheme
                        val dot = when (state) {
                            SourceState.OK -> colors.primary
                            SourceState.DEGRADED -> colors.tertiary
                            SourceState.DOWN, SourceState.COOLING -> colors.error
                            SourceState.UNKNOWN -> colors.outline
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(8.dp).background(dot, CircleShape))
                            Column {
                                Text(name, style = MaterialTheme.typography.bodyLarge)
                                val success = health.lastSuccessAt?.let { "最近成功 ${formatRelativeTime(it)}" } ?: "暂无成功记录"
                                Text("${state.label} · $success", style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
        }
    }
}
