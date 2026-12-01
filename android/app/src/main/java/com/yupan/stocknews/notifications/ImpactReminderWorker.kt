package com.yupan.stocknews.notifications

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import com.yupan.stocknews.data.DataUnavailableException
import com.yupan.stocknews.data.Instrument
import java.time.Instant
import com.yupan.stocknews.data.StockRepository
import java.io.IOException
import java.time.LocalTime
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withContext

class ImpactReminderWorker(context: Context, parameters: WorkerParameters) : CoroutineWorker(context, parameters) {
    override suspend fun doWork(): Result = try {
        poll()
    } catch (_: DataUnavailableException) {
        Result.retry()
    } catch (_: IOException) {
        Result.retry()
    }

    private suspend fun poll(): Result {
        val context = applicationContext
        val store = ImpactReminderStore(context)
        ImpactNotifications.createChannel(context)
        if (!store.updateAvailability(ImpactNotifications.canPost(context))) return Result.success()
        val poll = store.pollWindow() ?: return Result.success()
        if (poll.preferences.isQuietAt(LocalTime.now())) {
            return Result.success()
        }
        val repository = StockRepository(context)
        val connection = repository.ensureConnection()
        val settings = repository.settings.first()
        if (settings.demoMode) return Result.success()
        if (connection.connection == null) return Result.retry()

        if (poll.preferences.watchlistOnly) repository.syncWatchlist(settings)
        val startedAt = Instant.now()
        val feed = repository.alertNews(settings, poll.since, poll.preferences.threshold, poll.preferences.watchlistOnly)
        if (!poll.preferences.watchlistOnly && feed.items.any { it.alertResolution != null }) {
            try {
                repository.syncWatchlist(settings)
            } catch (_: DataUnavailableException) {
                // Use the local watchlist for resolution matching if synchronization is unavailable.
            }
        }
        val watchlist = repository.watchlist.first().associateBy(Instrument::id)
        withContext(NonCancellable) {
            if (!ImpactNotifications.canPost(context)) return@withContext
            val batch = store.reserveBatch(feed, watchlist.keys, poll, startedAt) ?: return@withContext
            repository.cacheAlertArticle(settings, batch.primary.news)
            ImpactNotifications.postBatch(context, batch, watchlist)
        }
        return Result.success()
    }
}
