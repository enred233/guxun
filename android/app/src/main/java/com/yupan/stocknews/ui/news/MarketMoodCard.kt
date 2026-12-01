package com.yupan.stocknews.ui.news

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.MarketMood
import com.yupan.stocknews.ui.formatLocalDateTime
import com.yupan.stocknews.ui.theme.LocalMarketColors

@Composable
internal fun MarketMoodCard(mood: MarketMood, onOpenNews: (String) -> Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val movement = LocalMarketColors.current
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = colors.surfaceContainerLow,
    ) {
        Column(Modifier.fillMaxWidth()) {
            Column(
                Modifier.fillMaxWidth().clickable(role = Role.Button) { expanded = !expanded }.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("今日情绪 · ", style = MaterialTheme.typography.titleMedium)
                    Text(
                        mood.mood, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium,
                        color = when (mood.mood) {
                            "偏多" -> movement.up
                            "偏空" -> movement.down
                            else -> colors.onSurfaceVariant
                        },
                    )
                    Icon(
                        if (expanded) Icons.Default.KeyboardArrowUp else Icons.Default.KeyboardArrowDown,
                        contentDescription = if (expanded) "收起情绪详情" else "展开情绪详情",
                    )
                }
                Text(mood.headline, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                Text("数据时间 ${formatLocalDateTime(mood.asOf)}", style = MaterialTheme.typography.bodySmall,
                    color = colors.onSurfaceVariant)
            }
            if (expanded) {
                Column(
                    Modifier.padding(start = 16.dp, end = 16.dp, bottom = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text("利好 ${mood.bullish} 条 · 利空 ${mood.bearish} 条", style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
                    if (mood.hotSectors.isNotEmpty()) {
                        Text("热门板块 · ${mood.hotSectors.joinToString("、")}", style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
                    }
                    if (mood.top.isNotEmpty()) Spacer(Modifier.height(4.dp))
                    mood.top.take(3).forEach { news ->
                        Text(
                            headlineText(news.title).title,
                            Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(8.dp))
                                .clickable(role = Role.Button) { onOpenNews(news.newsId) }
                                .padding(vertical = 8.dp),
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.primary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
}
