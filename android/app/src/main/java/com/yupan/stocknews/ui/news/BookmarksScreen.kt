package com.yupan.stocknews.ui.news

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.NewsBookmark
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.market.MarketTopBar
import kotlinx.coroutines.launch

@Composable
internal fun BookmarksScreen(
    entries: List<NewsBookmark>?,
    onBack: () -> Unit,
    onNews: (String) -> Unit,
    onRemove: (NewsItem) -> Unit,
) {
    var pendingId by rememberSaveable { mutableStateOf<String?>(null) }
    val pending = pendingId?.let { id -> entries?.firstOrNull { it.item.id == id }?.item }
    if (pending != null) {
        AlertDialog(
            onDismissRequest = { pendingId = null },
            title = { Text("移除这条收藏？") },
            text = { Text(headlineText(pending.title, pending.summary).title, maxLines = 3, overflow = TextOverflow.Ellipsis) },
            confirmButton = {
                TextButton(onClick = {
                    pendingId = null
                    onRemove(pending)
                }) { Text("移除") }
            },
            dismissButton = { TextButton(onClick = { pendingId = null }) { Text("取消") } },
        )
    }
    Scaffold(topBar = { MarketTopBar("收藏", onBack) }) { padding ->
        LazyColumn(
            Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            when {
                entries == null -> item { LoadingCards() }
                entries.isEmpty() -> item { EmptyState("在新闻详情点书签即可收藏，最多 200 条", "返回", onBack) }
                else -> items(entries, key = { it.item.id }) { entry ->
                    SwipeBookmarkCard(entry.item, onClick = { onNews(entry.item.id) }, onRemoveRequest = { pendingId = entry.item.id })
                }
            }
        }
    }
}

@Composable
private fun SwipeBookmarkCard(item: NewsItem, onClick: () -> Unit, onRemoveRequest: () -> Unit) {
    val swipe = rememberSwipeToDismissBoxState()
    val scope = rememberCoroutineScope()
    val colors = MaterialTheme.colorScheme
    SwipeToDismissBox(
        state = swipe,
        modifier = Modifier.clip(RoundedCornerShape(16.dp)),
        enableDismissFromStartToEnd = false,
        onDismiss = { direction ->
            if (direction == SwipeToDismissBoxValue.EndToStart) {
                onRemoveRequest()
                scope.launch { swipe.reset() }
            }
        },
        backgroundContent = {
            if (swipe.dismissDirection == SwipeToDismissBoxValue.EndToStart) {
                Box(
                    Modifier.fillMaxSize().background(colors.errorContainer).padding(end = 24.dp),
                    contentAlignment = Alignment.CenterEnd,
                ) { Text("移除收藏", color = colors.onErrorContainer) }
            }
        },
    ) {
        HotNewsCard(item, onClick, modifier = Modifier.semantics {
            customActions = listOf(CustomAccessibilityAction("移除收藏") {
                onRemoveRequest()
                true
            })
        })
    }
}
