package com.yupan.stocknews.ui.news

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.SignalStats
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SignalGuideSheet(stats: SignalStats?, onDismiss: () -> Unit) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val scope = rememberCoroutineScope()
    val colors = MaterialTheme.colorScheme
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 24.dp)) {
            Column(
                modifier = Modifier.weight(1f, fill = false)
                    .verticalScroll(rememberScrollState())
                    .padding(bottom = 12.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Text(
                    "怎么看信号",
                    modifier = Modifier.semantics { heading() },
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                )
                Surface(
                    shape = RoundedCornerShape(18.dp),
                    color = colors.surface,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(
                        Modifier.padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        SignalGuideRow(Signal.POSITIVE, "消息可能改善公司经营或市场预期。")
                        SignalGuideRow(Signal.NEGATIVE, "消息可能给公司经营或市场预期带来压力。")
                        SignalGuideRow(Signal.NEUTRAL, "消息的影响方向暂不明确。")
                    }
                }
                Row(
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    ImpactBadge(86.0)
                    GuideBody("影响分为 0–100。分数越高，算法估计这条消息对相关股票的潜在影响越大。")
                }
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        NewsGlyph(NewsSymbol.Warning, Modifier.size(20.dp), colors.tertiary)
                        Text(
                            "未经证实 · 可信度 35/100",
                            color = colors.tertiary,
                            style = MaterialTheme.typography.labelLarge,
                        )
                    }
                    GuideBody("可信度是对消息来源可靠程度的估计。遇到传闻，可以查看原文和正式公告核实。")
                }
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        "为什么不构成投资建议",
                        modifier = Modifier.semantics { heading() },
                        style = MaterialTheme.typography.titleSmall,
                    )
                    GuideBody("算法依据公开消息估计影响，实际股价可能往不同方向走。算法也不了解你的财务状况和风险承受能力。")
                }
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("境内怎么买", Modifier.semantics { heading() }, style = MaterialTheme.typography.titleSmall)
                    GuideBody("A 股主板没有额外资产门槛，港股通的资产门槛为 50 万元。新开通创业板、科创板或北交所均需 2 年交易经验，前 20 个交易日日均资产要求分别为 10 万、50 万和 50 万元。")
                    GuideBody("普通境内证券账户无法直接买美股，可通过 QDII ETF 间接参与，留意溢价（成交价高于基金净值）。")
                }
                stats?.let {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("历史表现", Modifier.semantics { heading() }, style = MaterialTheme.typography.titleSmall)
                        GuideBody("总体 · ${it.overall.description()}")
                        GuideBody("近 30 天 · ${it.last30d.description()}")
                        GuideBody("历史表现不代表未来，仅供参考")
                    }
                }
            }
            FilledTonalButton(
                onClick = {
                    scope.launch {
                        sheetState.hide()
                        if (!sheetState.isVisible) onDismiss()
                    }
                },
                modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
            ) {
                Text("知道了")
            }
        }
    }
}

@Composable
private fun SignalGuideRow(signal: Signal, description: String) {
    Row(
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        SignalPill(signal)
        GuideBody(description)
    }
}

@Composable
private fun GuideBody(text: String) {
    Text(
        text,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        style = MaterialTheme.typography.bodyMedium,
    )
}
