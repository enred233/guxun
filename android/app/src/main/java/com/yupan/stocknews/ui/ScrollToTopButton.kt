package com.yupan.stocknews.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.launch

@Composable
internal fun ScrollToTopButton(listState: LazyListState, onReachedTop: () -> Unit = {}) {
    val visible by remember(listState) { derivedStateOf { listState.firstVisibleItemIndex >= 3 } }
    val scope = rememberCoroutineScope()
    AnimatedVisibility(visible) {
        IconButton(
            onClick = {
                scope.launch {
                    listState.animateScrollToItem(0)
                    onReachedTop()
                }
            },
        ) {
            Icon(Icons.Default.KeyboardArrowUp, contentDescription = "回到顶部")
        }
    }
}
