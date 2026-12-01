package com.yupan.stocknews.ui

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.view.Window
import android.widget.Toast
import androidx.activity.compose.ReportDrawnWhen
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContentTransitionScope
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.yupan.stocknews.BuildConfig
import com.yupan.stocknews.data.DigestKind
import com.yupan.stocknews.ui.news.finishMoodPoll
import com.yupan.stocknews.data.ServerInfo
import com.yupan.stocknews.ui.news.BookmarksScreen
import com.yupan.stocknews.data.SignalStats
import com.yupan.stocknews.data.isLanServer
import com.yupan.stocknews.notifications.ImpactReminderSettings
import com.yupan.stocknews.notifications.ImpactReminderStore
import com.yupan.stocknews.notifications.rememberImpactReminderState
import com.yupan.stocknews.ui.market.SearchScreen
import com.yupan.stocknews.ui.market.StockDetailScreen
import com.yupan.stocknews.ui.market.WatchlistScreen
import com.yupan.stocknews.ui.news.DigestScreen
import com.yupan.stocknews.ui.news.DigestSnapshot
import com.yupan.stocknews.ui.news.HotScreen
import com.yupan.stocknews.ui.news.HotSource
import com.yupan.stocknews.ui.news.NewsDetailScreen
import com.yupan.stocknews.ui.news.SignalGuideSheet
import com.yupan.stocknews.ui.settings.ConnectionDiagnosticsScreen
import com.yupan.stocknews.ui.settings.HotConnectionStatus
import com.yupan.stocknews.ui.settings.WatchlistTransferControls
import com.yupan.stocknews.ui.settings.BackendDiagnosticsCard
import com.yupan.stocknews.ui.settings.SettingsScreen
import com.yupan.stocknews.ui.settings.hotConnectionStatus
import com.yupan.stocknews.ui.settings.needsServerSetup
import com.yupan.stocknews.ui.theme.StockNewsTheme
import com.yupan.stocknews.ui.theme.isDarkTheme
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

private enum class Tab(val route: String, val title: String, val icon: ImageVector) {
    HOT(AppRoutes.HOT, "热点", Icons.AutoMirrored.Filled.List),
    WATCH(AppRoutes.WATCHLIST, "自选", Icons.Filled.Star),
    SETTINGS("settings", "我的", Icons.Filled.Person),
}

internal class LanPermissionPrompt(var attempted: Boolean = false) {
    fun launch(automatic: Boolean, request: () -> Unit) {
        if (automatic && attempted) return
        attempted = true
        request()
    }
}

private val idArgument = listOf(navArgument("id") { type = NavType.StringType })

@Composable
fun StockNewsApp(
    model: AppViewModel,
    window: Window,
    launchRoute: StateFlow<String?>,
    onLaunchRouteOpened: (String) -> Unit,
) {
    val settings by model.settings.collectAsStateWithLifecycle()
    val moodFeed = remember(model, settings.serverUrl, settings.demoMode) {
        model.marketMood.forServer(settings.serverUrl.takeUnless { settings.demoMode })
    }
    val connection by model.connection.collectAsStateWithLifecycle()
    val welcomeCompleted by model.welcomeCompleted.collectAsStateWithLifecycle()
    val setupRequired = needsServerSetup(
        BuildConfig.DEFAULT_SERVER_URL, BuildConfig.SERVER_CANDIDATES, settings.manualServerUrl,
    )
    val opensHot = remember { launchRoute.value == null || launchRoute.value == AppRoutes.HOT }
    if (opensHot) {
        val initialFeed = model.hot.collectAsStateWithLifecycle()
        ReportDrawnWhen {
            val feed = initialFeed.value
            welcomeCompleted == false ||
                (welcomeCompleted == true && when (connection.hotConnectionStatus(settings, feed.source, setupRequired)) {
                    HotConnectionStatus.Connecting -> false
                    HotConnectionStatus.SetupRequired, HotConnectionStatus.DemoAvailable, HotConnectionStatus.Offline -> true
                    HotConnectionStatus.Ready -> feed.source != HotSource.Loading &&
                        (feed.items.isNotEmpty() || feed.nextCursor == null || feed.error != null)
                })
        }
    }
    val context = LocalContext.current
    var pendingLanAction by remember { mutableStateOf<(() -> Unit)?>(null) }
    val lanPrompt = rememberSaveable(saver = androidx.compose.runtime.saveable.Saver(
        save = { prompt: LanPermissionPrompt -> prompt.attempted }, restore = { LanPermissionPrompt(it) },
    )) { LanPermissionPrompt() }
    val lanPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val action = pendingLanAction
        pendingLanAction = null
        if (granted) action?.invoke() else model.lanAccessDenied()
    }
    fun withLanAccess(required: Boolean, automatic: Boolean = false, action: () -> Unit) {
        if (required && Build.VERSION.SDK_INT >= 37 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_LOCAL_NETWORK) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            lanPrompt.launch(automatic) {
                pendingLanAction = action
                lanPermission.launch(Manifest.permission.ACCESS_LOCAL_NETWORK)
            }
        } else {
            action()
        }
    }
    LaunchedEffect(connection.needsLanPermission, welcomeCompleted) {
        if (welcomeCompleted == true && connection.needsLanPermission) {
            withLanAccess(true, automatic = true) { model.retryConnection() }
        }
    }
    LaunchedEffect(model, context, welcomeCompleted) {
        if (welcomeCompleted == true) {
            model.announcements.collect { message ->
                Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
            }
        }
    }
    val dark = isDarkTheme(settings.theme)
    SideEffect {
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        controller.isAppearanceLightStatusBars = !dark
        controller.isAppearanceLightNavigationBars = !dark
    }
    var showSignalGuide by rememberSaveable { mutableStateOf(false) }
    StockNewsTheme(theme = settings.theme, dynamicColor = settings.dynamicColor, redUp = settings.redUp) {
        when (welcomeCompleted) {
            null -> {
                Surface(modifier = Modifier.fillMaxSize()) {}
                return@StockNewsTheme
            }
            false -> {
                WelcomeScreen(
                    onContinue = model::completeWelcome,
                    setupRequired = setupRequired,
                    connection = connection,
                    onTestServer = { address, token ->
                        withLanAccess(isLanServer(address)) { model.testServer(address, token) }
                    },
                    onSaveServer = { address, token ->
                        withLanAccess(isLanServer(address)) { model.saveServer(address, token, finishWelcome = true) }
                    },
                )
                return@StockNewsTheme
            }
            true -> Unit
        }
        val reminders = rememberImpactReminderState()
        val controller = rememberNavController()
        val entry by controller.currentBackStackEntryAsState()
        val owner = LocalLifecycleOwner.current
        LaunchedEffect(launchRoute, controller, owner) {
            owner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
                launchRoute.filterNotNull().collect { route ->
                    val current = controller.currentBackStackEntry ?: controller.currentBackStackEntryFlow.first()
                    val tab = Tab.entries.firstOrNull { it.route == route }
                    if (tab != null) {
                        controller.openTab(tab, restoreTabState = false)
                    } else {
                        val currentRoute = current.arguments?.getString("id")?.let { id ->
                            when (current.destination.route) {
                                "news/{id}" -> AppRoutes.news(id)
                                "stock/{id}" -> AppRoutes.stock(id)
                                else -> null
                            }
                        }
                        AppRoutes.openDetail(route, currentRoute ?: current.destination.route, current.savedStateHandle) {
                            controller.navigate(it)
                        }
                    }
                    onLaunchRouteOpened(route)
                }
            }
        }
        val currentRoute = entry?.destination?.route
        val onTab = currentRoute == null || Tab.entries.any { it.route == currentRoute }
        val openNews: (String) -> Unit = { controller.navigate(AppRoutes.news(it)) }
        val openStock: (String) -> Unit = { controller.navigate(AppRoutes.stock(it)) }
        val back: () -> Unit = { controller.popBackStack() }

        Scaffold(
            contentWindowInsets = WindowInsets(0, 0, 0, 0),
            bottomBar = {
                if (onTab) {
                    val colors = MaterialTheme.colorScheme
                    NavigationBar(containerColor = colors.surfaceContainer) {
                        Tab.entries.forEach { tab ->
                            NavigationBarItem(
                                selected = currentRoute == tab.route || currentRoute == null && tab == Tab.HOT,
                                onClick = { controller.openTab(tab) },
                                icon = { Icon(tab.icon, contentDescription = null) },
                                label = { Text(tab.title) },
                                colors = NavigationBarItemDefaults.colors(
                                    selectedIconColor = colors.onSecondaryContainer,
                                    selectedTextColor = colors.onSurface,
                                    indicatorColor = colors.secondaryContainer,
                                ),
                            )
                        }
                    }
                }
            },
        ) { padding ->
            NavHost(
                navController = controller,
                startDestination = Tab.HOT.route,
                modifier = Modifier.fillMaxSize().padding(padding).consumeWindowInsets(padding),
                enterTransition = {
                    fadeIn(tween(160)) +
                        slideIntoContainer(AnimatedContentTransitionScope.SlideDirection.Left, tween(180)) { it / 32 }
                },
                exitTransition = { fadeOut(tween(130)) },
                popEnterTransition = {
                    fadeIn(tween(160)) +
                        slideIntoContainer(AnimatedContentTransitionScope.SlideDirection.Right, tween(180)) { it / 32 }
                },
                popExitTransition = { fadeOut(tween(130)) },
            ) {
                composable(Tab.HOT.route) {
                    val state by model.hot.collectAsStateWithLifecycle()
                    val marketState by model.watch.collectAsStateWithLifecycle()
                    val config = settings.dataPreferences()
                    val mood by moodFeed.collectAsStateWithLifecycle()
                    val owner = LocalLifecycleOwner.current
                    LaunchedEffect(owner) {
                        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                            launch { model.refreshMarketPage(watchlist = false) }
                            while (isActive) {
                                model.pollHot()
                                delay(60_000)
                            }
                        }
                    }
                    val live = state.source == HotSource.Live && !config.demoMode
                    LaunchedEffect(owner, config, connection.active?.address, live) {
                        if (live && config.serverUrl.isNotBlank()) {
                            owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                                while (isActive) {
                                    moodFeed.finishMoodPoll(attempt { model.repository.marketMood(config) })
                                    delay(60_000)
                                }
                            }
                        }
                    }
                    HotScreen(
                        mood = mood,
                        watchlistSyncError = marketState.syncError,
                        state = state,
                        onFiltersChange = model::changeHotFilters,
                        onRefresh = model::refreshHot,
                        onOpenNews = openNews,
                        onLoadMore = model::loadMoreHot,
                        onAcceptNew = model::acceptPendingHot,
                        markets = marketState.markets,
                        indexQuotes = marketState.indexQuotes,
                        onShowSignalGuide = { showSignalGuide = true },
                        connectionStatus = connection.hotConnectionStatus(settings, state.source, setupRequired),
                        reconnecting = connection.busy,
                        onReconnect = model::refreshHot,
                        onUseDemo = { model.changeDemo(true) },
                        onConfigureServer = { controller.openTab(Tab.SETTINGS) },
                    )
                }
                composable(Tab.WATCH.route) { route ->
                    val state by model.watch.collectAsStateWithLifecycle()
                    val instruments by model.instruments.collectAsStateWithLifecycle()
                    val sparklines by model.sparklines.collectAsStateWithLifecycle()
                    LaunchedEffect(route, model) {
                        route.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                            model.refreshMarketPage(watchlist = true)
                        }
                    }
                    WatchlistScreen(
                        instruments = instruments,
                        quotes = state.quotes,
                        markets = state.markets,
                        refreshing = state.refreshing,
                        statusMessage = listOfNotNull(state.statusMessage, state.syncError).joinToString("\n"),
                        showQuoteWarning = !settings.demoMode && state.quoteSourceDegraded && !state.quoteWarningDismissed,
                        onDismissQuoteWarning = model::dismissQuoteWarning,
                        onRefresh = model::refreshWatchlist,
                        onSearch = { controller.navigate("search") },
                        onOpenStock = openStock,
                        onRemove = model::removeInstrument,
                        onRestore = { item, index -> model.addInstrument(item, index) },
                        sparklines = sparklines,
                        newsSummaries = state.newsSummaries,
                        newsFromCache = state.newsFromCache,
                        newsUnavailable = state.newsUnavailable,
                    )
                }
                composable(Tab.SETTINGS.route) {
                    val config = settings.dataPreferences()
                    val check by model.repository.connectionDiagnostics.collectAsStateWithLifecycle(initialValue = null)
                    val generation = check?.takeIf { it.address == config.serverUrl }?.generation
                    var info by remember(config, generation) { mutableStateOf<ServerInfo?>(null) }
                    LaunchedEffect(config, connection.active?.address, generation) {
                        if (connection.active?.address == config.serverUrl) {
                            attempt { model.repository.aboutInfo(config) }.onSuccess { info = it }
                        }
                    }
                    SettingsScreen(
                        serverInfo = info,
                        watchlistTransfer = {
                            androidx.compose.runtime.key(config) {
                                val current by model.repository.watchlist.collectAsStateWithLifecycle(initialValue = null)
                                WatchlistTransferControls(current, config.demoMode, connection.active?.address == config.serverUrl) {
                                    model.repository.importWatchlist(config, it)
                                }
                            }
                        },
                        liveDiagnostics = {
                            if (!config.demoMode && config.credential != null && connection.active?.address == config.serverUrl) {
                                androidx.compose.runtime.key(config, generation) {
                                    BackendDiagnosticsCard { model.repository.backendDiagnostics(config) }
                                }
                            }
                        },
                        settings = settings,
                        connection = connection,
                        onSave = { address, token ->
                            withLanAccess(isLanServer(address)) { model.saveServer(address, token) }
                        },
                        onReconnect = model::retryConnection,
                        onTest = { address, token ->
                            withLanAccess(isLanServer(address)) { model.testServer(address, token) }
                        },
                        onRequestLanAccess = { withLanAccess(true) { model.retryConnection() } },
                        onDemoChange = model::changeDemo,
                        onColorChange = model::changeColors,
                        onThemeChange = model::changeTheme,
                        onDynamicColorChange = model::changeDynamicColor,
                        reminderSettings = { ImpactReminderSettings(reminders) },
                        onShowSignalGuide = { showSignalGuide = true },
                        onOpenDiagnostics = { controller.navigate("connection-diagnostics") },
                        onOpenBookmarks = { controller.navigate("bookmarks") },
                    )
                }
                composable("bookmarks") {
                    val entries by model.repository.bookmarks.entries.collectAsStateWithLifecycle(initialValue = null)
                    BookmarksScreen(entries, back, openNews, onRemove = { model.setBookmarked(it, false) })
                }
                composable("connection-diagnostics") {
                    val diagnostics by model.repository.connectionDiagnostics.collectAsStateWithLifecycle(initialValue = null)
                    val configuredAddress = settings.manualServerUrl.ifBlank { settings.serverUrl }
                    ConnectionDiagnosticsScreen(
                        configuredAddress = configuredAddress,
                        connection = connection,
                        diagnostics = diagnostics,
                        onBack = back,
                        onRetry = {
                            withLanAccess(connection.needsLanPermission || isLanServer(configuredAddress)) { model.retryConnection() }
                        },
                    )
                }
                for (kind in DigestKind.entries) {
                    composable(AppRoutes.digest(kind)) {
                        val reports = remember(context, kind) {
                            ImpactReminderStore(context).latestDigest(kind).map(::DigestSnapshot)
                        }
                        val snapshot by reports.collectAsStateWithLifecycle(initialValue = null)
                        DigestScreen(kind, snapshot, back, openNews)
                    }
                }
                composable("news/{id}", arguments = idArgument) { route ->
                    val id = requireNotNull(route.arguments?.getString("id"))
                    val handle = route.savedStateHandle
                    val detail = viewModel {
                        NewsDetailViewModel(model.repository, id, model.foregroundRefresh, handle.newsDetailRefresh, model::onLiveNewsDetail)
                    }
                    val state by detail.state.collectAsStateWithLifecycle()
                    val entries by model.repository.bookmarks.entries.collectAsStateWithLifecycle(initialValue = null)
                    NewsDetailScreen(
                        state, back, handle::refreshNewsDetail, openStock,
                        shareText = model.repository::shareText,
                        bookmarked = entries?.any { it.item.id == id },
                        onBookmarkChange = model::setBookmarked,
                    )
                }
                composable("search") {
                    val search = viewModel {
                        InstrumentSearchViewModel(model.repository, model.foregroundRefresh, createSavedStateHandle())
                    }
                    val searchState by search.state.collectAsStateWithLifecycle()
                    val selected by model.instruments.collectAsStateWithLifecycle()
                    SearchScreen(
                        query = searchState.query,
                        results = searchState.results,
                        selectedIds = selected.mapTo(mutableSetOf()) { it.id },
                        loading = searchState.loading,
                        error = searchState.error,
                        onQueryChange = search::changeQuery,
                        onRetry = search::retry,
                        onAdd = { model.addInstrument(it) },
                        onBack = back,
                    )
                }
                composable("stock/{id}", arguments = idArgument) { route ->
                    val id = requireNotNull(route.arguments?.getString("id"))
                    val detail = viewModel {
                        StockDetailViewModel(model.repository, id, model.foregroundRefresh, createSavedStateHandle())
                    }
                    val state by detail.state.collectAsStateWithLifecycle()
                    StockDetailScreen(
                        instrumentId = id,
                        instrument = state.instrument,
                        quote = state.quote,
                        range = state.range,
                        history = state.history,
                        relatedNews = state.relatedNews,
                        newsSummary = state.newsSummary,
                        newsCachedAt = state.newsUpdatedAt.takeIf { state.newsFromCache },
                        newsError = state.newsError,
                        historyLoading = state.historyLoading,
                        historyError = state.historyError,
                        loading = state.loading,
                        error = state.error,
                        onRangeChange = detail::changeRange,
                        onOpenNews = openNews,
                        onRetry = detail::retry,
                        onBack = back,
                        sessionStats = state.sessionStats,
                        serverQuoteMissing = state.serverQuoteMissing,
                    )
                }
            }
        }
        if (showSignalGuide) {
            val config = settings.dataPreferences()
            var stats by remember(config) { mutableStateOf<SignalStats?>(null) }
            LaunchedEffect(config) { stats = attempt { model.repository.signalStats(config) }.getOrNull() }
            SignalGuideSheet(stats, onDismiss = { showSignalGuide = false })
        }
    }
}

private fun NavHostController.openTab(tab: Tab, restoreTabState: Boolean = true) {
    if (currentDestination?.route == tab.route) return
    navigate(tab.route) {
        popUpTo(graph.findStartDestination().id) { saveState = restoreTabState }
        launchSingleTop = true
        restoreState = restoreTabState
    }
}
