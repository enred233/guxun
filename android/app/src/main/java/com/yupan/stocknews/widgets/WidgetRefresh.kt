package com.yupan.stocknews.widgets

import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import androidx.glance.appwidget.updateAll
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.DataUnavailableException
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.StockRepository
import com.yupan.stocknews.data.instantOrNull
import com.yupan.stocknews.data.validPrice
import java.io.IOException
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

internal object WidgetRefresh {
    private const val periodicName = "home_widgets_periodic"
    private const val immediateName = "home_widgets_now"

    fun request(context: Context) {
        val bindings = WidgetBindings(context)
        if (!bindings.any) return
        val manager = WorkManager.getInstance(context)
        // Cached quotes can age into a warning even while the launcher is offline.
        val interval = if (bindings.watch) 15L else 30L
        val network = if (bindings.watch) NetworkType.NOT_REQUIRED else NetworkType.CONNECTED
        val periodic = PeriodicWorkRequestBuilder<WidgetRefreshWorker>(interval, TimeUnit.MINUTES)
            .setInitialDelay(interval, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(network).build())
            .build()
        manager.enqueueUniquePeriodicWork(periodicName, ExistingPeriodicWorkPolicy.UPDATE, periodic)
        manager.enqueueUniqueWork(
            immediateName,
            ExistingWorkPolicy.REPLACE,
            OneTimeWorkRequestBuilder<WidgetRefreshWorker>().build(),
        )
    }

    fun cancelIfUnused(context: Context) {
        if (WidgetBindings(context).any) return
        val manager = WorkManager.getInstance(context)
        manager.cancelUniqueWork(periodicName)
        manager.cancelUniqueWork(immediateName)
    }
}

private class WidgetBindings(context: Context) {
    private val manager = AppWidgetManager.getInstance(context)

    val hot = manager.getAppWidgetIds(ComponentName(context, HotWidgetReceiver::class.java)).isNotEmpty()
    val watch = manager.getAppWidgetIds(ComponentName(context, WatchWidgetReceiver::class.java)).isNotEmpty()
    val any: Boolean get() = hot || watch
}

class WidgetRefreshWorker(context: Context, parameters: WorkerParameters) : CoroutineWorker(context, parameters) {
    override suspend fun doWork(): Result = try {
        refreshLock.withLock { refresh() }
        Result.success()
    } catch (_: IOException) {
        Result.retry()
    }

    private suspend fun refresh() = coroutineScope {
        val context = applicationContext
        val bindings = WidgetBindings(context)
        if (!bindings.any) return@coroutineScope

        val repo = StockRepository(context)
        val connected = repo.ensureConnection().connection != null
        val settings = repo.settings.first()
        val cache = WidgetCache(context)
        val saved = cache.data.first()
        val hot = async {
            if (!bindings.hot) return@async null
            val previous = cache.headlines(saved, settings)
            if (!connected && !settings.demoMode && previous != null) return@async previous
            val feed = available { repo.news(settings) } ?: return@async previous
            WidgetSnapshot(
                settings.widgetServer,
                feed.updatedAt.toString(),
                feed.items.take(3).map { WidgetHeadline(it.id, it.title, it.signal, it.impactScore, it.unverified) },
            )
        }
        val watch = async {
            if (!bindings.watch) return@async null
            loadWatchSnapshot(repo, settings, connected, cache.stocks(saved, settings))
        }
        val headlines = hot.await()
        val stocks = watch.await()
        val current = repo.settings.first()
        if (settings.demoMode == current.demoMode && settings.widgetServer == current.widgetServer) {
            cache.save(settings, headlines, stocks)
        }
        if (bindings.hot) HotWidget().updateAll(context)
        if (bindings.watch) WatchWidget().updateAll(context)
    }

    private suspend fun loadWatchSnapshot(
        repo: StockRepository,
        settings: AppSettings,
        connected: Boolean,
        previous: WidgetSnapshot<WidgetStock>?,
    ): WidgetSnapshot<WidgetStock> {
        val canFetch = connected || settings.demoMode
        val synced = settings.demoMode || connected && available { repo.syncWatchlist(settings) } != null
        val instruments = repo.watchlist.first().take(4)
        val quotes = if (canFetch && (synced || instruments.isNotEmpty())) {
            available { repo.quotes(settings, instruments.map(Instrument::id)) }
                ?.takeIf { it.source == DataSource.LIVE || it.source == DataSource.DEMO }
        } else {
            null
        }
        val latest = quotes?.items.orEmpty().associateBy(Quote::instrumentId)
        val cached = previous?.items.orEmpty().associateBy(WidgetStock::id)
        val previousTime = previous?.updatedAt?.let(::instantOrNull)
        val now = Instant.now()
        val stocks = instruments.map { instrument ->
            instrument.widgetStock(latest[instrument.id], cached[instrument.id], previousTime, now)
        }
        // Keep the oldest successful refresh in the footer when some rows came from the cache.
        val updatedAt = if (stocks.isEmpty()) {
            if (synced) now else previousTime
        } else {
            stocks.mapNotNull(WidgetStock::updatedAtMillis).minOrNull()?.let(Instant::ofEpochMilli)
        }
        return WidgetSnapshot(settings.widgetServer, updatedAt?.toString(), stocks)
    }

    private suspend fun <T> available(fetch: suspend () -> T): T? = try {
        fetch()
    } catch (_: DataUnavailableException) {
        null
    }

    private companion object {
        val refreshLock = Mutex()
    }
}

internal fun Instrument.widgetStock(quote: Quote?, saved: WidgetStock?, previousTime: Instant?, now: Instant): WidgetStock {
    val price = quote?.last.validPrice()
    val change = quote?.changePct?.takeIf(Double::isFinite)
    if (quote != null && (price != null || (saved?.last == null && change != null))) {
        return WidgetStock(id, displayName, change, now.toEpochMilli(), quote.timing, price, quote.currency)
    }
    // Keep the price and its original quote time together when a refresh misses this symbol.
    if (saved != null && (saved.last != null || saved.changePct != null)) {
        return saved.copy(
            name = displayName,
            updatedAtMillis = saved.updatedAtMillis ?: previousTime?.toEpochMilli(),
            timing = saved.timing?.copy(stale = true),
        )
    }
    return WidgetStock(id, displayName, null)
}
