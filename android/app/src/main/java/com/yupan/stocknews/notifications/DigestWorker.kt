package com.yupan.stocknews.notifications

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.await
import androidx.work.workDataOf
import com.yupan.stocknews.data.DataUnavailableException
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.MarketSchedule
import com.yupan.stocknews.data.StockRepository
import java.io.IOException
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.flow.first

private val tolerance = Duration.ofMinutes(15)

internal fun inDigestWindow(target: Instant, now: Instant) =
    now >= target.minus(tolerance) && now <= target.plus(tolerance)

internal fun nextDigestAt(kind: DigestKind, now: Instant): Instant {
    val zone = ZoneId.of(Market.A.timezone)
    var date = now.atZone(zone).toLocalDate()
    var target = date.atTime(kind.time).atZone(zone).toInstant()
    while (!MarketSchedule.isWeekday(date) || now > target.plus(tolerance)) {
        date = date.plusDays(1)
        target = date.atTime(kind.time).atZone(zone).toInstant()
    }
    return target
}

class DigestWorker(context: Context, parameters: WorkerParameters) : CoroutineWorker(context, parameters) {
    override suspend fun doWork(): Result {
        val kind = DigestKind.fromWire(inputData.getString("kind")) ?: return Result.success()
        val target = Instant.ofEpochMilli(inputData.getLong("target", 0))
        val context = applicationContext
        val store = ImpactReminderStore(context)
        try {
            if (!store.preferences.first().digestEnabled(kind)) return Result.success()
            val now = Instant.now()
            // Queue the next Shanghai session independently of today's network, holiday or HTTP result.
            enqueue(context, kind, maxOf(now, target.plus(tolerance).plusMillis(1)))
            if (!inDigestWindow(target, now) || !ImpactNotifications.canPost(context)) return Result.success()
            val repository = StockRepository(context)
            val connection = repository.ensureConnection()
            val settings = repository.settings.first()
            if (settings.demoMode) return Result.success()
            if (connection.connection == null) return Result.retry()
            val digest = repository.tradingDigest(settings, kind, now) ?: return Result.success()
            if (ImpactNotifications.canPost(context) && store.reserveDigest(kind, target, digest)) {
                ImpactNotifications.postDigest(context, kind, digest)
            }
            return Result.success()
        } catch (_: DataUnavailableException) {
            return Result.retry()
        } catch (_: IOException) {
            return Result.retry()
        }
    }

    internal companion object {
        private fun tag(kind: DigestKind) = "market_digest_${kind.wire}"

        suspend fun schedule(context: Context, kind: DigestKind, enabled: Boolean) {
            if (enabled) enqueue(context, kind, Instant.now())
            else WorkManager.getInstance(context).cancelAllWorkByTag(tag(kind)).await()
        }

        private suspend fun enqueue(context: Context, kind: DigestKind, from: Instant) {
            val target = nextDigestAt(kind, from)
            val delay = Duration.between(Instant.now(), target).toMillis().coerceAtLeast(0)
            val request = OneTimeWorkRequestBuilder<DigestWorker>()
                .setInitialDelay(delay, TimeUnit.MILLISECONDS)
                .addTag(tag(kind))
                .setInputData(workDataOf("kind" to kind.wire, "target" to target.toEpochMilli()))
                .build()
            WorkManager.getInstance(context).enqueueUniqueWork(
                "${tag(kind)}_${target.toEpochMilli()}", ExistingWorkPolicy.KEEP, request,
            ).await()
        }
    }
}
