package com.yupan.stocknews

import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.runtime.CompositionLocalProvider
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.yupan.stocknews.notifications.ImpactNotifications
import com.yupan.stocknews.ui.AppRoutes
import com.yupan.stocknews.ui.AppViewModel
import com.yupan.stocknews.ui.StockNewsApp
import com.yupan.stocknews.ui.market.LocalQuoteNow
import com.yupan.stocknews.ui.market.quoteClock
import com.yupan.stocknews.widgets.WidgetLinks
import com.yupan.stocknews.widgets.WidgetRefresh
import java.time.Instant
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val model: AppViewModel by viewModels()
    private val launchRoute = MutableStateFlow<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        installSplashScreen()
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        ImpactNotifications.createChannel(this)
        launchRoute.value = if (savedInstanceState == null) {
            routeFrom(intent)
        } else {
            savedInstanceState.getString(PENDING_ROUTE)
        }
        setContent {
            val now = quoteClock.collectAsStateWithLifecycle(initialValue = Instant.now())
            CompositionLocalProvider(LocalQuoteNow provides now.value) {
                StockNewsApp(
                    model,
                    window,
                    launchRoute = launchRoute,
                    onLaunchRouteOpened = { opened -> launchRoute.compareAndSet(opened, null) },
                )
            }
        }
        lifecycleScope.launch {
            var firstForeground = true
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                val checkOnStart = !firstForeground || savedInstanceState != null || launchRoute.value != null
                firstForeground = false
                launch {
                    model.refreshInForeground(networkChanges(checkOnStart).onEach {
                        WidgetRefresh.request(this@MainActivity)
                    })
                }
                launch {
                    combine(model.settings, model.instruments, ::Pair).collect { WidgetRefresh.request(this@MainActivity) }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        routeFrom(intent)?.let { launchRoute.value = it }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString(PENDING_ROUTE, launchRoute.value)
        super.onSaveInstanceState(outState)
    }

    private fun routeFrom(intent: Intent): String? {
        ImpactNotifications.digestKindFrom(intent)?.let { return AppRoutes.digest(it) }
        val news = ImpactNotifications.newsIdFrom(intent) ?: WidgetLinks.newsIdFrom(intent)
        if (news != null) return AppRoutes.news(news)
        val instrument = WidgetLinks.instrumentIdFrom(intent)
        if (instrument != null) return AppRoutes.stock(instrument)
        return when {
            ImpactNotifications.opensHotFrom(intent) || WidgetLinks.opensHotFrom(intent) -> AppRoutes.HOT
            WidgetLinks.opensWatchlistFrom(intent) -> AppRoutes.WATCHLIST
            else -> null
        }
    }

    private fun networkChanges(checkOnStart: Boolean): Flow<Unit> = callbackFlow {
        val connectivity = getSystemService(ConnectivityManager::class.java)
        val callback = object : ConnectivityManager.NetworkCallback() {
            private var current = connectivity.activeNetwork
            private var validated = connectivity.getNetworkCapabilities(current)
                ?.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)

            override fun onAvailable(network: Network) {
                if (current != network) {
                    current = network
                    validated = null
                    trySend(Unit)
                }
            }

            override fun onLost(network: Network) {
                if (current == network) {
                    current = null
                    validated = null
                    trySend(Unit)
                }
            }

            override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) {
                if (current != network) return
                val ready = capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                if (validated == false && ready) trySend(Unit)
                validated = ready
            }
        }
        connectivity.registerDefaultNetworkCallback(callback)
        if (checkOnStart) trySend(Unit)
        awaitClose { connectivity.unregisterNetworkCallback(callback) }
    }

    private companion object {
        const val PENDING_ROUTE = "pending_launch_route"
    }
}
