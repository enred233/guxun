package com.yupan.stocknews.notifications

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import com.yupan.stocknews.MainActivity
import com.yupan.stocknews.R
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.MarketDigest
import com.yupan.stocknews.data.NewsItem
import java.util.concurrent.TimeUnit

internal object ImpactNotifications {
    const val channelId = "watchlist_impact"
    private const val workName = "watchlist_impact_reminders"
    private const val openNewsAction = "com.yupan.stocknews.action.OPEN_ALERT"
    private const val openHotAction = "com.yupan.stocknews.action.OPEN_ALERT_SUMMARY"
    private const val openDigestAction = "com.yupan.stocknews.action.OPEN_DIGEST"
    private const val newsIdExtra = "com.yupan.stocknews.extra.NEWS_ID"

    fun createChannel(context: Context) {
        val impact = NotificationChannel(channelId, "高影响提醒", NotificationManager.IMPORTANCE_DEFAULT).apply {
            description = "按所选范围合并高影响新闻和传闻"
        }
        context.getSystemService(NotificationManager::class.java)?.createNotificationChannel(impact)
    }

    fun hasRuntimePermission(context: Context): Boolean = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
        PackageManager.PERMISSION_GRANTED

    fun channelBlocked(context: Context): Boolean = channelBlocked(context, channelId)

    private fun channelBlocked(context: Context, channel: String): Boolean =
        context.getSystemService(NotificationManager::class.java)
            ?.getNotificationChannel(channel)?.importance == NotificationManager.IMPORTANCE_NONE

    fun canPost(context: Context): Boolean = hasRuntimePermission(context) &&
        NotificationManagerCompat.from(context).areNotificationsEnabled() && !channelBlocked(context)

    fun schedule(context: Context, enabled: Boolean) {
        val workManager = WorkManager.getInstance(context)
        if (enabled) {
            val request = PeriodicWorkRequestBuilder<ImpactReminderWorker>(15, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .build()
            workManager.enqueueUniquePeriodicWork(workName, ExistingPeriodicWorkPolicy.KEEP, request)
        } else {
            workManager.cancelUniqueWork(workName)
        }
    }

    fun newsIdFrom(intent: Intent): String? = intent.takeIf { it.action == openNewsAction }
        ?.getStringExtra(newsIdExtra)?.takeIf(String::isNotBlank)

    fun opensHotFrom(intent: Intent): Boolean = intent.action == openHotAction

    fun digestKindFrom(intent: Intent): DigestKind? =
        if (intent.action == openDigestAction) DigestKind.fromWire(intent.data?.lastPathSegment) else null

    fun postDigest(context: Context, kind: DigestKind, digest: MarketDigest) {
        if (!canPost(context)) return
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
            action = openDigestAction
            data = Uri.Builder().scheme("stocknews").authority("digest").appendPath(kind.wire).build()
        }
        val open = PendingIntent.getActivity(context, 0, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val notification = builder(context, channelId, open)
            .setContentTitle(kind.label)
            .setContentText(digest.headline)
            .setStyle(NotificationCompat.BigTextStyle().bigText(digest.notificationText()))
            .setOnlyAlertOnce(false)
            .build()
        post(context, "digest_${kind.wire}", 100, notification)
    }

    fun postBatch(context: Context, batch: ReminderBatch, watchlist: Map<String, Instrument>) {
        if (!canPost(context)) return
        val news = batch.primary.news
        val copy = reminderCopy(news, watchlist)
        val notification = builder(context, channelId, launchIntent(context, news)).apply {
            if (batch.stories.size == 1) {
                setContentTitle(copy.title)
                setContentText(copy.body)
                setStyle(NotificationCompat.BigTextStyle().bigText(copy.body))
            } else {
                val title = if (news.alertResolution == null) "${batch.stories.size} 条高影响消息" else copy.title
                val inbox = NotificationCompat.InboxStyle().setBigContentTitle(title)
                batch.stories.take(5).forEach {
                    val line = reminderCopy(it.news, watchlist).title
                    inbox.addLine(if (it.news.alertResolution != null) line else reminderHeadline(it.news, line))
                }
                setContentTitle(title)
                setContentText(reminderHeadline(news, copy.title))
                setStyle(inbox)
            }
        }.build()
        post(context, news.id, news.alertResolution?.let { it.ordinal + 1 } ?: 0, notification)
    }

    private fun launchIntent(context: Context, news: NewsItem): PendingIntent {
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
            action = openNewsAction
            data = Uri.Builder().scheme("stocknews").authority("alert").appendPath(news.id).build()
            putExtra(newsIdExtra, news.id)
        }
        return PendingIntent.getActivity(
            context, 0, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun builder(context: Context, channel: String, open: PendingIntent): NotificationCompat.Builder =
        NotificationCompat.Builder(context, channel)
            .setSmallIcon(R.drawable.ic_impact_notification)
            .setContentIntent(open)
            .setCategory(NotificationCompat.CATEGORY_EVENT)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setOnlyAlertOnce(true)
            .setAutoCancel(true)

    private fun post(context: Context, tag: String?, id: Int, notification: Notification) {
        try {
            NotificationManagerCompat.from(context).notify(tag, id, notification)
        } catch (_: SecurityException) {
            // The user can revoke notification permission while a poll is in progress.
        }
    }
}
