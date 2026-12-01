package com.yupan.stocknews.widgets

import android.appwidget.AppWidgetManager
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.datastore.preferences.core.Preferences
import androidx.glance.ColorFilter
import androidx.glance.GlanceComposable
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.GlanceTheme
import androidx.glance.ImageProvider
import androidx.glance.LocalContext
import androidx.glance.LocalSize
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.action.actionStartActivity
import androidx.glance.appwidget.appWidgetBackground
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.lazy.LazyColumn
import androidx.glance.appwidget.provideContent
import androidx.glance.background
import androidx.glance.color.ColorProvider as DayNightColorProvider
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.ColumnScope
import androidx.glance.layout.Row
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.padding
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import com.yupan.stocknews.R
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.StockRepository
import com.yupan.stocknews.data.marketForInstrument
import com.yupan.stocknews.ui.formatLocalClock
import com.yupan.stocknews.ui.market.QuoteFreshness
import com.yupan.stocknews.ui.market.changeText
import com.yupan.stocknews.ui.market.freshness
import com.yupan.stocknews.ui.market.priceText
import com.yupan.stocknews.ui.market.staleLabel
import com.yupan.stocknews.ui.parseTimestamp
import com.yupan.stocknews.ui.theme.MarketColors
import com.yupan.stocknews.ui.theme.marketColors
import java.time.Instant
import kotlin.math.roundToInt
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first

abstract class StockWidgetReceiver : GlanceAppWidgetReceiver() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        super.onUpdate(context, appWidgetManager, appWidgetIds)
        WidgetRefresh.request(context)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        WidgetRefresh.cancelIfUnused(context)
    }
}

class HotWidgetReceiver : StockWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = HotWidget()
}

class WatchWidgetReceiver : StockWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = WatchWidget()
}

internal class HotWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Exact

    override suspend fun provideGlance(context: Context, id: GlanceId): Unit =
        provideSnapshot(context, WidgetCache::headlines) { settings, snapshot ->
            val local = LocalContext.current
            val compact = LocalSize.current.height < 132.dp
            WidgetFrame(R.string.widget_hot_title, WidgetLinks.openHot(local), settings, snapshot, compact) {
                val headlines = snapshot?.items.orEmpty()
                if (headlines.isEmpty()) {
                    EmptyRows(R.string.widget_hot_empty, GlanceModifier.defaultWeight())
                }
                headlines.forEach { headline ->
                    Row(
                        GlanceModifier.defaultWeight().fillMaxWidth()
                            .clickable(actionStartActivity(WidgetLinks.openNews(local, headline.id))),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        SignalCapsule(headline.signal, settings.redUp, compact)
                        Text(
                            if (headline.unverified) local.getString(R.string.widget_unverified_title, headline.title)
                            else headline.title,
                            modifier = GlanceModifier.defaultWeight().padding(horizontal = 8.dp),
                            style = TextStyle(
                                color = GlanceTheme.colors.onSurface,
                                fontSize = if (compact) 12.sp else 13.sp,
                            ),
                            maxLines = 1,
                        )
                        Text(
                            local.getString(R.string.widget_impact, headline.impact.roundToInt()),
                            style = TextStyle(
                                color = GlanceTheme.colors.primary,
                                fontSize = if (compact) 10.sp else 11.sp,
                                fontWeight = FontWeight.Medium,
                            ),
                            maxLines = 1,
                        )
                    }
                }
            }
        }
}

internal class WatchWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Exact

    override suspend fun provideGlance(context: Context, id: GlanceId): Unit =
        provideSnapshot(context, WidgetCache::stocks) { settings, snapshot ->
            val local = LocalContext.current
            val compact = LocalSize.current.height < 132.dp
            val now = Instant.now()
            val warning = widgetQuoteWarning(snapshot?.items.orEmpty(), now)
            WidgetFrame(R.string.widget_watch_title, WidgetLinks.openWatchlist(local), settings, snapshot, compact, warning) {
                val stocks = snapshot?.items.orEmpty()
                if (stocks.isEmpty()) {
                    EmptyRows(R.string.widget_watch_empty, GlanceModifier.defaultWeight())
                } else {
                    LazyColumn(GlanceModifier.defaultWeight().fillMaxWidth()) {
                        items(stocks.size) { index ->
                            WatchWidgetRow(stocks[index], settings.redUp, now, compact)
                        }
                    }
                }
            }
        }
}

internal fun WidgetStock.freshness(now: Instant): QuoteFreshness? =
    if (last == null && changePct == null) null else timing.freshness(marketForInstrument(id), now)

@Composable
@GlanceComposable
private fun WatchWidgetRow(stock: WidgetStock, redUp: Boolean, now: Instant, compact: Boolean) {
    val colors = GlanceTheme.colors
    val size = if (compact) 11.sp else 12.sp
    val status = stock.freshness(now)
    val changeColor = when {
        stock.changePct == null -> colors.onSurfaceVariant
        stock.changePct > 0 -> marketColor(redUp) { it.up }
        stock.changePct < 0 -> marketColor(redUp) { it.down }
        else -> colors.onSurfaceVariant
    }
    Column(
        GlanceModifier.fillMaxWidth()
            .clickable(actionStartActivity(WidgetLinks.openInstrument(LocalContext.current, stock.id)))
            .padding(vertical = 1.dp),
    ) {
        Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                stock.name,
                modifier = GlanceModifier.defaultWeight().padding(end = 4.dp),
                style = TextStyle(color = colors.onSurface, fontSize = size),
                maxLines = 1,
            )
            Text(
                changeText(stock.changePct),
                style = TextStyle(color = changeColor, fontSize = size),
                maxLines = 1,
            )
        }
        Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                priceText(stock.last, stock.currency),
                style = TextStyle(
                    color = if (status == QuoteFreshness.STALE) colors.onSurfaceVariant else colors.onSurface,
                    fontSize = size,
                    fontWeight = FontWeight.Medium,
                ),
                maxLines = 1,
            )
            if (status != null) {
                Text(
                    status.label,
                    modifier = GlanceModifier.padding(start = 4.dp),
                    style = TextStyle(color = colors.onSurfaceVariant, fontSize = if (compact) 9.sp else 10.sp),
                    maxLines = 1,
                )
            }
        }
    }
}

internal fun widgetQuoteWarning(stocks: List<WidgetStock>, now: Instant): String? =
    stocks.mapNotNull { stock ->
        val timing = stock.timing ?: return@mapNotNull null
        val label = timing.staleLabel(marketForInstrument(stock.id), now) ?: return@mapNotNull null
        (parseTimestamp(timing.asOf) ?: Instant.MAX) to label
    }.minByOrNull { it.first }?.second

private suspend fun <T> GlanceAppWidget.provideSnapshot(
    context: Context,
    read: WidgetCache.(Preferences, AppSettings) -> WidgetSnapshot<T>?,
    content: @Composable @GlanceComposable (AppSettings, WidgetSnapshot<T>?) -> Unit,
): Nothing {
    val cache = WidgetCache(context)
    val data = combine(StockRepository(context).settings, cache.data) { settings, values ->
        settings to cache.read(values, settings)
    }
    val initial = data.first()
    provideContent {
        val state by data.collectAsState(initial)
        GlanceTheme { content(state.first, state.second) }
    }
}

@Composable
@GlanceComposable
private fun WidgetFrame(
    title: Int,
    destination: Intent,
    settings: AppSettings,
    snapshot: WidgetSnapshot<*>?,
    compact: Boolean,
    quoteWarning: String? = null,
    content: @Composable @GlanceComposable ColumnScope.() -> Unit,
) {
    val local = LocalContext.current
    val surface = GlanceTheme.colors.widgetBackground
    val background = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
        GlanceModifier.background(surface).cornerRadius(android.R.dimen.system_app_widget_background_radius)
    } else {
        GlanceModifier.roundedFill(surface)
    }
    Column(
        background.fillMaxSize().appWidgetBackground()
            .padding(horizontal = if (compact) 9.dp else 12.dp, vertical = if (compact) 5.dp else 9.dp),
    ) {
        Text(
            local.getString(title),
            modifier = GlanceModifier.fillMaxWidth().clickable(actionStartActivity(destination))
                .padding(bottom = if (compact) 1.dp else 3.dp),
            style = TextStyle(
                color = GlanceTheme.colors.primary,
                fontSize = if (compact) 13.sp else 15.sp,
                fontWeight = FontWeight.Bold,
            ),
            maxLines = 1,
        )
        content()
        val updated = snapshot?.updatedAt?.let(::parseTimestamp)?.let(::formatLocalClock)
        val footer = when {
            quoteWarning != null -> if (settings.demoMode) "演示 · $quoteWarning" else quoteWarning
            updated == null -> local.getString(R.string.widget_unavailable)
            settings.demoMode -> local.getString(R.string.widget_demo_updated_at, updated)
            else -> local.getString(R.string.widget_updated_at, updated)
        }
        Text(
            footer,
            modifier = GlanceModifier.fillMaxWidth().padding(top = if (compact) 1.dp else 3.dp),
            style = TextStyle(
                color = if (quoteWarning != null) GlanceTheme.colors.tertiary else GlanceTheme.colors.onSurfaceVariant,
                fontSize = if (compact) 9.sp else 10.sp,
            ),
            maxLines = 1,
        )
    }
}

@Composable
@GlanceComposable
private fun EmptyRows(message: Int, modifier: GlanceModifier) {
    Box(modifier.fillMaxWidth(), contentAlignment = Alignment.CenterStart) {
        Text(
            LocalContext.current.getString(message),
            style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 12.sp),
            maxLines = 1,
        )
    }
}

@Composable
@GlanceComposable
private fun SignalCapsule(signal: Signal, redUp: Boolean, compact: Boolean) {
    val (foreground, background) = when (signal) {
        Signal.POSITIVE -> marketColor(redUp) { it.up } to marketColor(redUp) { it.upContainer }
        Signal.NEGATIVE -> marketColor(redUp) { it.down } to marketColor(redUp) { it.downContainer }
        Signal.NEUTRAL -> marketColor(redUp) { it.flat } to marketColor(redUp) { it.flatContainer }
    }
    Text(
        signal.label,
        modifier = GlanceModifier.roundedFill(background)
            .padding(horizontal = 5.dp, vertical = if (compact) 0.dp else 1.dp),
        style = TextStyle(color = foreground, fontSize = 10.sp, fontWeight = FontWeight.Medium),
        maxLines = 1,
    )
}

private fun GlanceModifier.roundedFill(color: ColorProvider): GlanceModifier =
    background(ImageProvider(R.drawable.widget_rounded_background), colorFilter = ColorFilter.tint(color))

private fun marketColor(
    redUp: Boolean,
    select: (MarketColors) -> Color,
): ColorProvider = DayNightColorProvider(
    day = select(marketColors(dark = false, redUp = redUp)),
    night = select(marketColors(dark = true, redUp = redUp)),
)
