package com.yupan.stocknews.ui.market

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSession
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.SessionStatus

@Composable
internal fun MarketOverview(
    markets: List<MarketSession>,
    indexQuotes: Map<Market, Quote>,
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val statuses = markets.associateBy(MarketSession::market)
    Surface(modifier, color = colors.surfaceContainer, shape = RoundedCornerShape(16.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Market.entries.forEach { market ->
                if (market != Market.A) {
                    VerticalDivider(Modifier.padding(horizontal = 3.dp).height(13.dp), color = colors.outlineVariant)
                }
                val status = statuses[market]?.status
                val (shortName, name) = when (market) {
                    Market.A -> "上证" to "上证指数"
                    Market.HK -> "恒生" to "恒生指数"
                    Market.US -> "纳指" to "纳斯达克指数"
                }
                val quote = indexQuotes[market]
                val change = quote?.changePct
                val warning = quote?.timing?.staleLabel(market, LocalQuoteNow.current, statuses[market])
                val changeLabel = change?.let(::changeText) ?: "涨跌幅暂无"
                FlowRow(
                    modifier = Modifier.weight(1f).clearAndSetSemantics {
                        contentDescription = listOfNotNull(market.label, sessionText(status), name, changeLabel, warning)
                            .joinToString("，")
                    },
                    horizontalArrangement = Arrangement.spacedBy(3.dp, Alignment.CenterHorizontally),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                    itemVerticalAlignment = Alignment.CenterVertically,
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Box(Modifier.size(5.dp).background(sessionColor(status), CircleShape))
                        Text(market.label, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
                        Text(shortName, style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
                    }
                    Text(
                        changeText(change),
                        style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                        color = changeColor(change),
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        softWrap = false,
                    )
                    if (warning != null) {
                        Text(warning, style = MaterialTheme.typography.labelSmall, color = colors.tertiary)
                    }
                }
            }
        }
    }
}

internal fun sessionText(status: SessionStatus?): String = when (status) {
    SessionStatus.OPEN -> "开盘"
    SessionStatus.PRE -> "盘前"
    SessionStatus.POST -> "盘后"
    SessionStatus.CLOSED, SessionStatus.HOLIDAY -> "休市"
    null -> "状态未知"
}

@Composable
internal fun sessionColor(status: SessionStatus?) = when (status) {
    SessionStatus.OPEN -> MaterialTheme.colorScheme.primary
    SessionStatus.PRE, SessionStatus.POST -> MaterialTheme.colorScheme.tertiary
    SessionStatus.CLOSED, SessionStatus.HOLIDAY, null -> MaterialTheme.colorScheme.outline
}
