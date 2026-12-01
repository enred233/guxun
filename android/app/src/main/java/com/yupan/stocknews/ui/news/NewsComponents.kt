package com.yupan.stocknews.ui.news

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.NewsInstrumentRef
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.RumorResolution
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.newsDisplayName
import com.yupan.stocknews.ui.formatRelativeTime
import com.yupan.stocknews.ui.market.changeColor
import com.yupan.stocknews.ui.market.changeText
import com.yupan.stocknews.ui.theme.LocalMarketColors
import com.yupan.stocknews.ui.theme.MarketColors
import kotlin.math.roundToInt

internal const val NEWS_DISCLAIMER = "信号由算法依据公开信息生成，仅供参考，不构成投资建议。"

@Composable
fun HotNewsCard(
    item: NewsItem,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    instrumentNames: Map<String, String> = emptyMap(),
    emphasizeResolution: Boolean = false,
) {
    val colors = MaterialTheme.colorScheme
    val shape = RoundedCornerShape(16.dp)
    val unverified = item.unverified
    val highImpact = item.impactScore >= 80
    val border = colors.tertiary.copy(alpha = 0.55f)
    val cardModifier = if (unverified) modifier.dashedRumorBorder(border) else modifier
    val container = if (unverified) {
        lerp(colors.surfaceContainerLow, colors.tertiaryContainer, 0.32f)
    } else {
        colors.surfaceContainerLow
    }

    Surface(
        onClick = onClick,
        modifier = cardModifier.fillMaxWidth().animateContentSize().then(
            if (highImpact) Modifier.semantics { stateDescription = "高影响" } else Modifier,
        ),
        shape = shape,
        color = container,
        contentColor = colors.onSurface,
    ) {
        val accent = if (unverified) colors.tertiary else colors.primary
        val content = if (highImpact) Modifier.drawWithCache {
            val width = 3.dp.toPx()
            val inset = 16.dp.toPx()
            onDrawBehind {
                drawRoundRect(accent, Offset(1.dp.toPx(), inset), Size(width, 28.dp.toPx()), CornerRadius(width / 2))
            }
        } else Modifier
        Column(content.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                SignalPill(item.signal)
                ImpactBadge(item.impactScore)
                NewsSourceAttribution(
                    item,
                    modifier = Modifier.weight(1f),
                    showRelatedCount = true,
                    emphasizeResolution = emphasizeResolution,
                )
            }

            if (unverified) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    NewsGlyph(NewsSymbol.Warning, Modifier.size(15.dp), colors.tertiary)
                    Text(
                        "未经证实 · 可信度 ${item.credibilityLabel}",
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.tertiary,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
            val headline = remember(item.title, item.summary) { headlineText(item.title, item.summary) }
            NewsCardHeadline(item, FontWeight.SemiBold, headline)
            val repeated = remember(headline.summary, item.reason) { repeatsSummary(headline.summary, item.reason) }
            if (item.reason.isNotBlank() && !repeated) {
                Text(item.reason, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant)
            }

            if (item.instruments.isNotEmpty()) {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    item.instruments.take(HOT_CARD_INSTRUMENT_LIMIT).forEach {
                        InstrumentChip(it, instrumentNames[it.instrumentId])
                    }
                    val additional = item.instruments.size - HOT_CARD_INSTRUMENT_LIMIT
                    if (additional > 0) {
                        Surface(shape = RoundedCornerShape(8.dp), color = colors.surfaceContainer) {
                            Text(
                                "+$additional",
                                Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                            )
                        }
                    }
                }
            } else if (item.eventType == "macro") {
                Text("宏观资讯", style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
            }
        }
    }
}

@Composable
internal fun NewsCardHeadline(
    item: NewsItem,
    fontWeight: FontWeight? = null,
    headline: NewsHeadlineText = headlineText(item.title, item.summary),
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            headline.title,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = if (item.resolution == RumorResolution.DENIED) FontWeight.Normal else fontWeight,
            color = if (item.resolution == RumorResolution.DENIED) MaterialTheme.colorScheme.onSurfaceVariant else LocalContentColor.current,
            maxLines = headline.cardMaxLines,
            overflow = TextOverflow.Ellipsis,
        )
        headline.summary?.takeUnless { it == headline.title }?.let {
            Text(it, style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
    }
}

internal val NewsItem.displaySourceName: String get() = mediaSourceName(sourceDisplay ?: sourceName, sourceType)

internal val NewsItem.credibilityLabel: String
    get() = credibility?.takeIf { it in 0..100 }?.let { "$it/100" } ?: "暂无"

@Composable
internal fun NewsSourceAttribution(
    item: NewsItem,
    modifier: Modifier = Modifier,
    color: Color = MaterialTheme.colorScheme.onSurfaceVariant,
    showRelatedCount: Boolean = false,
    emphasizeResolution: Boolean = false,
) {
    val colors = MaterialTheme.colorScheme
    val resolution = item.resolution
    val badge = when {
        resolution != null -> resolution.label
        item.isCommunity -> "社区热议"
        item.unverified -> "传闻"
        else -> null
    }
    FlowRow(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(5.dp, Alignment.End),
        verticalArrangement = Arrangement.spacedBy(3.dp),
        itemVerticalAlignment = Alignment.CenterVertically,
    ) {
        if (badge != null) {
            val prominent = emphasizeResolution && resolution != null
            val (foreground, container) = when {
                prominent -> LocalMarketColors.current.signalColors(
                    if (resolution == RumorResolution.CONFIRMED) Signal.POSITIVE else Signal.NEGATIVE,
                )
                resolution == RumorResolution.CONFIRMED -> colors.onSecondaryContainer to colors.secondaryContainer
                resolution == RumorResolution.DENIED -> colors.onSurfaceVariant to colors.surfaceContainer
                else -> colors.onTertiaryContainer to colors.tertiaryContainer
            }
            Surface(
                shape = RoundedCornerShape(8.dp),
                color = container,
                border = if (prominent) BorderStroke(1.dp, foreground) else null,
            ) {
                Text(
                    badge,
                    Modifier.padding(horizontal = if (prominent) 8.dp else 5.dp, vertical = if (prominent) 3.dp else 2.dp),
                    style = if (prominent) MaterialTheme.typography.labelMedium else MaterialTheme.typography.labelSmall,
                    color = foreground,
                    fontWeight = if (prominent) FontWeight.Bold else FontWeight.SemiBold,
                )
            }
        }
        Text(
            text = buildAnnotatedString {
                append(item.displaySourceName)
                if (showRelatedCount && item.relatedSources.isNotEmpty()) {
                    withStyle(SpanStyle(color = colors.primary, fontWeight = FontWeight.SemiBold)) {
                        append(" +${item.relatedSources.size}")
                    }
                }
                append(" · ${formatRelativeTime(item.publishedAt)}")
            },
            style = MaterialTheme.typography.bodySmall,
            color = color,
            textAlign = TextAlign.End,
        )
    }
}

private fun Modifier.dashedRumorBorder(color: Color): Modifier = drawWithCache {
    val stroke = 1.dp.toPx()
    val inset = stroke / 2
    val corner = 16.dp.toPx() - inset
    val dash = PathEffect.dashPathEffect(floatArrayOf(5.dp.toPx(), 4.dp.toPx()))
    onDrawWithContent {
        drawContent()
        drawRoundRect(
            color = color,
            topLeft = Offset(inset, inset),
            size = Size(size.width - stroke, size.height - stroke),
            cornerRadius = CornerRadius(corner, corner),
            style = Stroke(width = stroke, pathEffect = dash),
        )
    }
}

@Composable
private fun InstrumentChip(instrument: NewsInstrumentRef, resolvedName: String?) {
    val colors = MaterialTheme.colorScheme
    val market = LocalMarketColors.current
    Surface(shape = RoundedCornerShape(8.dp), color = colors.surfaceContainer) {
        Row(
            Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
            horizontalArrangement = Arrangement.spacedBy(5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            instrument.signal?.let { signal ->
                val arrow = when (signal) {
                    Signal.POSITIVE -> "↑"
                    Signal.NEGATIVE -> "↓"
                    Signal.NEUTRAL -> "→"
                }
                Text(
                    arrow,
                    modifier = Modifier.clearAndSetSemantics { contentDescription = "消息方向${signal.label}" },
                    style = MaterialTheme.typography.labelSmall,
                    color = market.signalColors(signal).first,
                    fontWeight = FontWeight.Bold,
                )
            }
            Text(
                instrument.newsDisplayName(resolvedName),
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
                modifier = Modifier.weight(1f, fill = false),
            )
            instrument.changePct?.let { percent ->
                Text(
                    changeText(percent),
                    style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                    fontWeight = FontWeight.SemiBold,
                    color = changeColor(percent),
                    maxLines = 1,
                )
            }
        }
    }
}

@Composable
internal fun SignalPill(signal: Signal, label: String = signal.label) {
    val (foreground, container) = LocalMarketColors.current.signalColors(signal)
    Text(
        label,
        modifier = Modifier.background(container, RoundedCornerShape(8.dp)).padding(horizontal = 8.dp, vertical = 4.dp),
        style = MaterialTheme.typography.labelMedium,
        color = foreground,
        fontWeight = FontWeight.SemiBold,
        maxLines = 1,
    )
}

private fun MarketColors.signalColors(signal: Signal): Pair<Color, Color> = when (signal) {
    Signal.POSITIVE -> up to upContainer
    Signal.NEGATIVE -> down to downContainer
    Signal.NEUTRAL -> flat to flatContainer
}

@Composable
internal fun ImpactBadge(score: Double) {
    val colors = MaterialTheme.colorScheme
    val fraction = (score / 100).toFloat().coerceIn(0f, 1f)
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            "影响 ${score.roundToInt()}",
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
            color = colors.primary,
            maxLines = 1,
        )
        ProgressTrack(
            fraction,
            colors.primary,
            colors.secondaryContainer,
            Modifier.width(48.dp).height(3.dp),
        )
    }
}

@Composable
internal fun ProgressTrack(fraction: Float, color: Color, track: Color, modifier: Modifier = Modifier) {
    Box(modifier.background(track, CircleShape)) {
        Box(Modifier.fillMaxWidth(fraction.coerceIn(0f, 1f)).fillMaxHeight().background(color, CircleShape))
    }
}

@Composable
internal fun NewsDisclaimer(modifier: Modifier = Modifier, text: String = NEWS_DISCLAIMER) {
    Text(
        text,
        modifier = modifier.fillMaxWidth(),
        textAlign = TextAlign.Center,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
internal fun NewsMessage(
    icon: NewsSymbol,
    title: String,
    description: String,
    action: String,
    onAction: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Box(
            modifier = Modifier.size(60.dp).background(MaterialTheme.colorScheme.secondaryContainer, RoundedCornerShape(20.dp)),
            contentAlignment = Alignment.Center,
        ) {
            NewsGlyph(icon, Modifier.size(28.dp), MaterialTheme.colorScheme.onSecondaryContainer)
        }
        Text(title, Modifier.padding(top = 16.dp), style = MaterialTheme.typography.titleMedium, textAlign = TextAlign.Center)
        Text(
            description,
            Modifier.padding(top = 6.dp),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
        )
        TextButton(onClick = onAction, modifier = Modifier.padding(top = 6.dp)) { Text(action) }
    }
}

internal enum class NewsSymbol { Info, Help, Tune, Warning, Empty, Offline, External, Bookmark, Bookmarked, Share }

@Composable
internal fun NewsGlyph(
    symbol: NewsSymbol,
    modifier: Modifier = Modifier,
    tint: Color = LocalContentColor.current,
    description: String? = null,
) {
    val glyphModifier = if (description == null) modifier else modifier.semantics { contentDescription = description }
    Canvas(glyphModifier) {
        val stroke = Stroke(1.7f, cap = StrokeCap.Round)
        withTransform({ scale(size.width / 24f, size.height / 24f, pivot = Offset.Zero) }) {
            when (symbol) {
                NewsSymbol.Share -> {
                    drawLine(tint, Offset(6f, 12f), Offset(18f, 5f), stroke.width)
                    drawLine(tint, Offset(6f, 12f), Offset(18f, 19f), stroke.width)
                    for (center in listOf(Offset(6f, 12f), Offset(18f, 5f), Offset(18f, 19f))) {
                        drawCircle(tint, 3f, center)
                    }
                }
                NewsSymbol.Bookmark, NewsSymbol.Bookmarked -> {
                    val bookmark = Path().apply {
                        moveTo(6f, 4f)
                        lineTo(18f, 4f)
                        lineTo(18f, 21f)
                        lineTo(12f, 17f)
                        lineTo(6f, 21f)
                        close()
                    }
                    if (symbol == NewsSymbol.Bookmarked) drawPath(bookmark, tint)
                    else drawPath(bookmark, tint, style = stroke)
                }
                NewsSymbol.Info, NewsSymbol.Help -> {
                    drawCircle(tint, 8.7f, Offset(12f, 12f), style = stroke)
                    if (symbol == NewsSymbol.Info) {
                        drawLine(tint, Offset(12f, 11.6f), Offset(12f, 16f), stroke.width, stroke.cap)
                        drawCircle(tint, 1f, Offset(12f, 8.2f))
                    } else {
                        val hook = Path().apply {
                            moveTo(9.6f, 9.1f)
                            cubicTo(9.6f, 6.5f, 14.7f, 6.2f, 14.7f, 9.3f)
                            cubicTo(14.7f, 11f, 12f, 11.1f, 12f, 13f)
                        }
                        drawPath(hook, tint, style = stroke)
                        drawCircle(tint, 1f, Offset(12f, 16.4f))
                    }
                }
                NewsSymbol.Tune -> {
                    drawLine(tint, Offset(4f, 6f), Offset(20f, 6f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(4f, 12f), Offset(20f, 12f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(4f, 18f), Offset(20f, 18f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(8f, 3.6f), Offset(8f, 8.4f), 2.4f, stroke.cap)
                    drawLine(tint, Offset(16f, 9.6f), Offset(16f, 14.4f), 2.4f, stroke.cap)
                    drawLine(tint, Offset(10f, 15.6f), Offset(10f, 20.4f), 2.4f, stroke.cap)
                }
                NewsSymbol.Warning -> {
                    val triangle = Path().apply {
                        moveTo(10.6f, 4.8f)
                        quadraticTo(12f, 2.2f, 13.4f, 4.8f)
                        lineTo(21f, 18f)
                        quadraticTo(22.4f, 20.4f, 19.6f, 20.4f)
                        lineTo(4.4f, 20.4f)
                        quadraticTo(1.6f, 20.4f, 3f, 18f)
                        close()
                    }
                    drawPath(triangle, tint, style = stroke)
                    drawLine(tint, Offset(12f, 9f), Offset(12f, 13.6f), stroke.width, stroke.cap)
                    drawCircle(tint, 1f, Offset(12f, 16.8f))
                }
                NewsSymbol.Empty -> {
                    drawRoundRect(tint, Offset(4f, 3f), Size(16f, 18f), CornerRadius(3f), style = stroke)
                    drawLine(tint, Offset(8f, 8f), Offset(16f, 8f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(8f, 12f), Offset(16f, 12f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(8f, 16f), Offset(13f, 16f), stroke.width, stroke.cap)
                }
                NewsSymbol.Offline -> {
                    drawArc(tint, 221f, 97f, false, Offset(2f, 5f), Size(20f, 14f), style = stroke)
                    drawArc(tint, 221f, 97f, false, Offset(5.3f, 9.3f), Size(13.4f, 9f), style = stroke)
                    drawArc(tint, 224f, 92f, false, Offset(9f, 13.6f), Size(6f, 4f), style = stroke)
                    drawCircle(tint, 1.1f, Offset(12f, 19.8f))
                    drawLine(tint, Offset(4f, 4f), Offset(20f, 20f), stroke.width, stroke.cap)
                }
                NewsSymbol.External -> {
                    val outline = Path().apply {
                        moveTo(12f, 5f)
                        lineTo(6.5f, 5f)
                        quadraticTo(4.5f, 5f, 4.5f, 7f)
                        lineTo(4.5f, 17.5f)
                        quadraticTo(4.5f, 19.5f, 6.5f, 19.5f)
                        lineTo(17f, 19.5f)
                        quadraticTo(19f, 19.5f, 19f, 17.5f)
                        lineTo(19f, 12f)
                    }
                    drawPath(outline, tint, style = stroke)
                    drawLine(tint, Offset(11f, 13f), Offset(19.5f, 4.5f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(14.7f, 4.5f), Offset(19.5f, 4.5f), stroke.width, stroke.cap)
                    drawLine(tint, Offset(19.5f, 4.5f), Offset(19.5f, 9.3f), stroke.width, stroke.cap)
                }
            }
        }
    }
}
