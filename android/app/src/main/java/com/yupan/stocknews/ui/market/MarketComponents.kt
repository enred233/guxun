package com.yupan.stocknews.ui.market

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.marketForInstrument
import com.yupan.stocknews.ui.parseTimestamp
import com.yupan.stocknews.ui.theme.LocalMarketColors
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.abs

internal val Currency.currencyLabel: String
    get() = when (this) {
        Currency.CNY -> "人民币"
        Currency.HKD -> "港元"
        Currency.USD -> "美元"
    }

internal fun priceText(value: Double?, currency: Currency? = null): String {
    if (value == null || !value.isFinite()) return "—"
    val format = if (currency == Currency.HKD) "%,.3f" else "%,.2f"
    return String.format(Locale.CHINA, format, value)
}

internal fun changeText(value: Double?): String {
    if (value == null || !value.isFinite()) return "—"
    if (value == 0.0) return "0.00%"
    return String.format(Locale.CHINA, "%+.2f%%", value)
}

internal fun compactNumber(value: Double?): String {
    if (value == null || !value.isFinite()) return "—"
    return when {
        abs(value) >= 100_000_000 -> "${priceText(value / 100_000_000)}亿"
        abs(value) >= 10_000 -> "${priceText(value / 10_000)}万"
        else -> String.format(Locale.CHINA, "%,.0f", value)
    }
}

internal fun chartTime(raw: String, pattern: String): String = parseTimestamp(raw)?.let {
    DateTimeFormatter.ofPattern(pattern, Locale.CHINA).withZone(ZoneId.systemDefault()).format(it)
} ?: "—"

internal fun quoteTime(quote: Quote): String {
    val delay = quote.delaySeconds
    val delayText = when {
        delay <= 0 -> "无已知延迟"
        delay < 60 -> "预计延迟 ${delay} 秒"
        else -> "预计延迟 ${delay / 60} 分钟"
    }
    val date = chartTime(quote.asOf, "MM-dd HH:mm:ss")
    return listOfNotNull(quote.currency.currencyLabel, quote.marketStatus?.let(::sessionText), date, delayText)
        .joinToString(" · ")
}

@Composable
internal fun QuoteMetadata(
    quote: Quote?,
    currency: Currency?,
    style: TextStyle,
) {
    val warning = quote?.timing?.staleLabel(marketForInstrument(quote.instrumentId), LocalQuoteNow.current)
    val text = when {
        quote == null -> listOfNotNull(currency?.currencyLabel, "行情暂无").joinToString(" · ")
        warning != null -> "${quote.currency.currencyLabel} · $warning"
        else -> quoteTime(quote)
    }
    Text(
        text,
        style = style.copy(fontFeatureSettings = "tnum"),
        color = if (warning != null) MaterialTheme.colorScheme.tertiary else MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
internal fun changeColor(changePct: Double?): Color {
    val colors = LocalMarketColors.current
    return when {
        changePct == null -> colors.flat
        changePct > 0.0 -> colors.up
        changePct < 0.0 -> colors.down
        else -> colors.flat
    }
}

@Composable
internal fun ChangePill(changePct: Double?, modifier: Modifier = Modifier) {
    val colors = LocalMarketColors.current
    val background = when {
        changePct == null -> colors.flatContainer
        changePct > 0.0 -> colors.upContainer
        changePct < 0.0 -> colors.downContainer
        else -> colors.flatContainer
    }
    Surface(modifier = modifier, color = background, contentColor = changeColor(changePct), shape = RoundedCornerShape(8.dp)) {
        Text(
            text = changeText(changePct),
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
            style = MaterialTheme.typography.labelMedium.copy(fontFeatureSettings = "tnum"),
            textAlign = TextAlign.Center,
            maxLines = 1
        )
    }
}

@Composable
internal fun MarketCode(instrumentSymbol: String?, market: Market) {
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        itemVerticalAlignment = Alignment.CenterVertically,
    ) {
        if (instrumentSymbol != null) {
            Text(
                instrumentSymbol,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall.copy(fontFeatureSettings = "tnum"),
            )
        }
        Surface(
            color = MaterialTheme.colorScheme.secondaryContainer,
            contentColor = MaterialTheme.colorScheme.onSecondaryContainer,
            shape = RoundedCornerShape(8.dp)
        ) {
            Text(
                market.badge,
                modifier = Modifier.padding(horizontal = 4.dp, vertical = 2.dp),
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Medium
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun MarketTopBar(
    title: String,
    onBack: (() -> Unit)? = null,
    actions: @Composable RowScope.() -> Unit = {},
) {
    TopAppBar(
        title = {
            Text(title, style = MaterialTheme.typography.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
        },
        navigationIcon = {
            if (onBack != null) {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                }
            }
        },
        actions = actions,
    )
}
