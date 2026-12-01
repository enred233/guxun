package com.yupan.stocknews.ui.news

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.data.MarketDigest
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.formatLocalDateTime
import com.yupan.stocknews.ui.market.MarketTopBar
import com.yupan.stocknews.ui.market.changeColor
import com.yupan.stocknews.ui.market.changeText

internal data class DigestSnapshot(val digest: MarketDigest?)

@Composable
internal fun DigestScreen(kind: DigestKind, snapshot: DigestSnapshot?, onBack: () -> Unit, onNews: (String) -> Unit) {
    val colors = MaterialTheme.colorScheme
    val shape = RoundedCornerShape(16.dp)
    val digest = snapshot?.digest
    Scaffold(topBar = { MarketTopBar(kind.label, onBack) }) { padding ->
        LazyColumn(
            Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            when {
                snapshot == null -> item { LoadingCards() }
                digest == null -> item { EmptyState("暂无${kind.label}", "返回", onBack) }
                else -> {
                    item {
                        Surface(shape = shape, color = colors.surfaceContainer) {
                            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(digest.headline, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium)
                                Text(formatLocalDateTime(digest.asOf), style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
                                FlowRow(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                                    digest.markets.forEach { index ->
                                        val name = index.label.ifBlank { index.market.label }
                                        Text("$name ${changeText(index.changePct)}", color = changeColor(index.changePct),
                                            style = MaterialTheme.typography.bodyMedium)
                                    }
                                }
                            }
                        }
                    }
                    items(digest.items, key = { it.newsId }) { news ->
                        Surface(onClick = { onNews(news.newsId) }, shape = shape, color = colors.surfaceContainerLow) {
                            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(headlineText(news.title).title, style = MaterialTheme.typography.titleMedium)
                                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically) {
                                    Signal.entries.find { it.label == news.signal }?.let { SignalPill(it) }
                                    news.impactScore?.let { ImpactBadge(it) }
                                    news.rumorLabel?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
