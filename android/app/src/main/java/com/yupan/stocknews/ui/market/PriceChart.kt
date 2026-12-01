package com.yupan.stocknews.ui.market

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.PricePoint
import com.yupan.stocknews.ui.parseTimestamp
import kotlin.math.abs

@Composable
fun PriceChart(
    history: PriceHistory,
    color: Color,
    modifier: Modifier = Modifier,
    interactive: Boolean = true,
    sessionLabel: String? = null,
) {
    val plot = remember(history) { createPlot(history) }
    if (plot == null) {
        Box(modifier, contentAlignment = Alignment.Center) {
            Text("暂无走势", color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
        }
        return
    }

    var selection by remember(plot, interactive) { mutableStateOf<Int?>(null) }
    val selectedPoint = selection?.let { plot.points[it] }
    val timePattern = if (history.range == "1d") "HH:mm" else "MM-dd"
    val markerPattern = if (history.range == "1d") "MM-dd HH:mm" else "yyyy-MM-dd"
    val colors = MaterialTheme.colorScheme
    val axisText = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum")
    val plotModifier = Modifier
        .semantics {
            contentDescription = selectedPoint?.let {
                "${chartTime(it.t, markerPattern)}，价格 ${priceText(it.p, history.currency)}"
            } ?: "价格走势"
            if (interactive && plot.points.size > 1) {
                customActions = listOf(
                    CustomAccessibilityAction("上一个价格") {
                        selection = ((selection ?: plot.points.size) - 1).coerceAtLeast(0)
                        true
                    },
                    CustomAccessibilityAction("下一个价格") {
                        selection = ((selection ?: -1) + 1).coerceAtMost(plot.points.lastIndex)
                        true
                    }
                )
            }
        }
        .then(
            if (interactive) Modifier
                .pointerInput(plot) {
                    detectTapGestures { point ->
                        val index = plot.nearest(point.x, size.width.toFloat(), 5.dp.toPx())
                        selection = index.takeUnless { it == selection }
                    }
                }
                .pointerInput(plot) {
                    detectHorizontalDragGestures(
                        onDragStart = { point ->
                            selection = plot.nearest(point.x, size.width.toFloat(), 5.dp.toPx())
                        }
                    ) { change, _ ->
                        selection = plot.nearest(change.position.x, size.width.toFloat(), 5.dp.toPx())
                    }
                }
            else Modifier
        )

    if (!interactive) {
        PlotCanvas(plot, color, null, false, modifier.then(plotModifier))
        return
    }

    Column(modifier) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                selectedPoint?.let { priceText(it.p, history.currency) } ?: "价格走势",
                style = MaterialTheme.typography.labelLarge.copy(fontFeatureSettings = "tnum"),
                color = if (selectedPoint == null) colors.onSurface else color,
                maxLines = 1
            )
            Text(
                selectedPoint?.let { chartTime(it.t, markerPattern) } ?: sessionLabel ?: "点按或滑动查看价格",
                style = axisText,
                color = colors.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }
        Spacer(Modifier.height(10.dp))
        Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PlotCanvas(plot, color, selection, true, Modifier.weight(1f).fillMaxSize().then(plotModifier))
            Column(
                modifier = Modifier.fillMaxHeight().padding(vertical = 1.dp),
                verticalArrangement = Arrangement.SpaceBetween,
                horizontalAlignment = Alignment.End
            ) {
                listOf(plot.high, (plot.high + plot.low) / 2, plot.low).forEach { level ->
                    Text(priceText(level, history.currency), style = axisText, color = colors.onSurfaceVariant, maxLines = 1)
                }
            }
        }
        Spacer(Modifier.height(5.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(chartTime(plot.points.first().t, timePattern), style = axisText, color = colors.onSurfaceVariant)
            if (plot.points.size > 1) {
                Text(chartTime(plot.points.last().t, timePattern), style = axisText, color = colors.onSurfaceVariant)
            }
        }
        if (plot.baseline != null) {
            Text(
                "虚线为昨收 ${priceText(plot.baseline, history.currency)}",
                modifier = Modifier.padding(top = 7.dp),
                style = axisText,
                color = colors.onSurfaceVariant
            )
        }
    }
}

@Composable
private fun PlotCanvas(
    plot: Plot,
    color: Color,
    selection: Int?,
    grid: Boolean,
    modifier: Modifier
) {
    val colors = MaterialTheme.colorScheme
    Canvas(modifier) {
        val inset = 5.dp.toPx().coerceAtMost(size.width / 4)
        val top = 4.dp.toPx().coerceAtMost(size.height / 4)
        val width = size.width - 2 * inset
        val height = size.height - 2 * top
        fun y(price: Double): Float = top + ((plot.high - price) / (plot.high - plot.low)).toFloat() * height
        fun position(index: Int): Offset = Offset(inset + plot.fractions[index] * width, y(plot.points[index].p))

        if (grid) {
            for (step in 0..2) {
                val level = top + height * step / 2
                drawLine(colors.outlineVariant.copy(alpha = 0.65f), Offset(inset, level), Offset(size.width - inset, level), 1.dp.toPx())
            }
        }

        val first = position(0)
        val last = position(plot.points.lastIndex)
        val line = if (plot.points.size > 1) {
            Path().apply {
                moveTo(first.x, first.y)
                for (index in 1..plot.points.lastIndex) {
                    val position = position(index)
                    lineTo(position.x, position.y)
                }
            }
        } else null
        if (line != null) {
            val fillBottom = size.height - top
            val fill = Path().apply {
                addPath(line)
                lineTo(last.x, fillBottom)
                lineTo(first.x, fillBottom)
                close()
            }
            drawPath(fill, Brush.verticalGradient(listOf(color.copy(alpha = if (grid) 0.22f else 0.16f), color.copy(alpha = 0.01f))))
        }

        val dash = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 4.dp.toPx()))
        plot.baseline?.let {
            val level = y(it)
            drawLine(colors.onSurfaceVariant.copy(alpha = 0.55f), Offset(inset, level), Offset(size.width - inset, level), 1.dp.toPx(), pathEffect = dash)
        }
        if (line != null) {
            drawPath(line, color, style = Stroke(if (grid) 2.2.dp.toPx() else 1.65.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
        val shown = selection?.let(::position) ?: last
        if (selection != null) {
            val crosshair = colors.onSurfaceVariant.copy(alpha = 0.7f)
            drawLine(crosshair, Offset(shown.x, top), Offset(shown.x, size.height - top), 1.dp.toPx(), pathEffect = dash)
            drawLine(crosshair, Offset(inset, shown.y), Offset(size.width - inset, shown.y), 1.dp.toPx(), pathEffect = dash)
            drawCircle(colors.surfaceContainerLow, radius = 5.dp.toPx(), center = shown)
        }
        if (grid || plot.points.size == 1) {
            drawCircle(color, radius = if (selection != null) 3.6.dp.toPx() else 2.6.dp.toPx(), center = shown)
        }
    }
}

private data class Plot(
    val points: List<PricePoint>,
    val fractions: List<Float>,
    val baseline: Double?,
    val low: Double,
    val high: Double
) {
    fun nearest(x: Float, fullWidth: Float, padding: Float): Int {
        val inset = padding.coerceAtMost(fullWidth / 4)
        val width = (fullWidth - 2 * inset).coerceAtLeast(1f)
        val target = ((x - inset) / width).coerceIn(0f, 1f)
        return fractions.indices.minBy { abs(fractions[it] - target) }
    }
}

private fun createPlot(history: PriceHistory): Plot? {
    val raw = history.points.filter { it.p.isFinite() }
    if (raw.isEmpty()) return null
    val timed = raw.map { point -> point to parseTimestamp(point.t)?.epochSecond }
    val hasTimestamps = timed.all { it.second != null }
    val sorted = if (hasTimestamps) timed.sortedBy { it.second } else timed
    val start = sorted.first().second
    val end = sorted.last().second
    val fractions = when {
        sorted.size == 1 -> listOf(0.5f)
        hasTimestamps && start != null && end != null && end > start ->
            sorted.map { ((requireNotNull(it.second) - start).toDouble() / (end - start)).toFloat() }
        else -> sorted.indices.map { it.toFloat() / sorted.lastIndex }
    }
    val points = sorted.map { it.first }
    val baseline = history.prevClose?.takeIf { history.range == "1d" && it.isFinite() && it > 0.0 }
    val values = points.map { it.p } + listOfNotNull(baseline)
    val min = values.min()
    val max = values.max()
    val padding = maxOf((max - min) * 0.10, maxOf(abs(max), abs(min)) * 0.001, 0.0001)
    return Plot(points, fractions, baseline, min - padding, max + padding)
}
