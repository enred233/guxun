package com.yupan.stocknews.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Proxy
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import okhttp3.Dns
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException

class ServerBindingTest {
    @get:Rule val folder = TemporaryFolder()
    private val file get() = File(folder.root, "stock.preferences_pb")
    private val firstToken = UUID.randomUUID().toString()
    private val secondToken = UUID.randomUUID().toString()
    private val local = InetAddress.getByName("127.0.0.1")
    private val client = OkHttpClient.Builder().proxy(Proxy.NO_PROXY).dns(object : Dns {
        override fun lookup(hostname: String) = listOf(local)
    }).build()
    private lateinit var server: HttpServer
    private val a get() = "http://a.example.test:${server.address.port}/stocks"
    private val b get() = "http://b.example.test:${server.address.port}/stocks"
    private val tailscale get() = "http://stock.example.ts.net:${server.address.port}/stocks"
    private val lan get() = "http://stock.local:${server.address.port}/stocks"
    private val retiredTunnel get() = "http://retired.trycloudflare.com:${server.address.port}/stocks"
    private val builtIns get() = BuiltInServers(listOf("", lan, tailscale, "$lan/"), firstToken)
    @Volatile private var unavailable = ""
    @Volatile private var redirectFrom = ""
    @Volatile private var restrictedServerInfo = ""

    // Store only credential labels so an assertion failure cannot print a token.
    private enum class Auth { NONE, FIRST, SECOND, UNKNOWN }
    private data class Received(val url: String, val auth: Auth)
    private val requests = CopyOnWriteArrayList<Received>()

    @Before
    fun start() {
        server = HttpServer.create(InetSocketAddress(local, 0), 0)
        server.createContext("/") { exchange ->
            val url = "http://${exchange.requestHeaders.getFirst("Host")}${exchange.requestURI}"
            val auth = when (exchange.requestHeaders.getFirst("X-Api-Token")) {
                null -> Auth.NONE
                firstToken -> Auth.FIRST
                secondToken -> Auth.SECOND
                else -> Auth.UNKNOWN
            }
            requests += Received(url, auth)
            val (code, body) = when {
                unavailable.isNotEmpty() && url.startsWith("$unavailable/") -> 503 to "{}"
                redirectFrom.isNotEmpty() && url == "$redirectFrom/v1/server-info" -> {
                    exchange.responseHeaders.add("Location", "$b/v1/server-info")
                    302 to "{}"
                }
                url.endsWith("/v1/health") -> 200 to """{"status":"ok"}"""
                (url.startsWith("$tailscale/v1/") || url.startsWith("$lan/v1/")) && auth == Auth.NONE -> 401 to "{}"
                restrictedServerInfo.isNotEmpty() && url == "$restrictedServerInfo/v1/server-info" -> 401 to "{}"
                url.endsWith("/v1/server-info") -> 200 to wireJson.encodeToString(ServerInfo(publicUrl = a, lanUrls = listOf(b)))
                url.endsWith("/v1/watchlist") -> 200 to """{"items":[]}"""
                else -> 404 to "{}"
            }
            val bytes = body.toByteArray()
            exchange.responseHeaders.add("Content-Type", "application/json")
            exchange.sendResponseHeaders(code, bytes.size.toLong())
            exchange.responseBody.use { it.write(bytes) }
        }
        server.start()
    }

    @After fun stop() = server.stop(0)

    private fun store(prefs: DataStore<Preferences>, servers: BuiltInServers = BuiltInServers(listOf(a, b), "")) =
        StockStore(prefs, servers) { emptyList() }

    private fun connections(store: StockStore) = ServerConnections(store, client) { true }

    @Test
    fun replacingAWithOfflineBInvalidatesOldSuccessAndRejectsLateResults() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs)
            val probes = connections(store)
            store.updateServerSettings(a, firstToken)
            val old = store.settings.first()
            val success = requireNotNull(probes.ensureConnection(false).connection)
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE), Received("$a/v1/server-info", Auth.FIRST)), requests)
            assertEquals(setOf(a, b), store.connectionOptions().cachedAddresses)
            assertEquals(a, store.connectionDiagnostics.first()?.address)

            unavailable = b
            requests.clear()
            store.updateServerSettings(b, secondToken)
            val current = store.connectionOptions()
            assertEquals(b, current.settings.serverUrl)
            assertTrue(current.cachedAddresses.isEmpty())
            assertNull(store.connectionDiagnostics.first())
            assertFalse(store.rememberConnectedServer(old, success, ServerInfo(publicUrl = a)))
            assertTrue(probes.ensureConnection(false).unavailable)
            // A regular data request can start before a connection check finishes.
            val api = serverApi(requireNotNull(normalizedServerBase(current.settings.serverUrl)), current.settings.credential, client)
            val failure = runCatching { api.watchlist() }.exceptionOrNull() as? HttpException
            assertEquals(503, failure?.code())
            failure?.response()?.errorBody()?.close()
            assertEquals(listOf(Received("$b/v1/health", Auth.NONE), Received("$b/v1/watchlist", Auth.SECOND)), requests)

            store.updateServerSettings(a, firstToken)
            assertFalse(store.rememberConnectedServer(old, success, ServerInfo(publicUrl = a)))
        }
    }

    @Test
    fun rotationUsesTheSameNormalizedBaseAndIgnoresMixedCandidatesAfterRestart() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs)
            store.updateServerSettings(a, firstToken)
            connections(store).ensureConnection(false)
            store.updateServerSettings(a.replace("a.example.test", "A.EXAMPLE.TEST") + "//", secondToken)
            assertTrue(store.connectionOptions().cachedAddresses.isEmpty())
            assertNull(store.connectionDiagnostics.first())
            prefs.edit { it[stringSetPreferencesKey("cached_server_urls")] = setOf(a, b, "$a/other") }
        }
        withPreferenceStore(file) { prefs ->
            val store = store(prefs)
            val probes = connections(store)
            requests.clear()
            unavailable = a
            assertTrue(probes.ensureConnection(false).unavailable)
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE)), requests)
            requests.clear()
            unavailable = ""
            assertEquals(a, probes.ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE), Received("$a/v1/server-info", Auth.SECOND)), requests)
        }
    }

    @Test
    fun testingAndSavingAnotherAddressCannotInheritTheSavedCredential() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs, BuiltInServers(listOf(a), secondToken))
            store.updateServerSettings(a, firstToken)
            val probes = connections(store)
            val base = requireNotNull(normalizedServerBase(b))
            probes.testConnection(base, null)
            probes.testConnection(base, secondToken)
            assertEquals(listOf(Auth.NONE, Auth.SECOND), requests.filter { it.url == "$b/v1/server-info" }.map { it.auth })
            assertEquals(a, store.settings.first().serverUrl)
            assertNull(store.connectionDiagnostics.first())

            requests.clear()
            probes.ensureConnection(false)
            assertEquals(Auth.FIRST, requests.last().auth)
            store.updateServerSettings(b, null)
            assertNull(store.settings.first().credential)
            requests.clear()
            probes.ensureConnection(false)
            assertEquals(listOf(Received("$b/v1/health", Auth.NONE), Received("$b/v1/server-info", Auth.NONE)), requests)
        }
    }

    @Test
    fun transportRejectsDifferentBasesAndDoesNotForwardCustomHeaderOnRedirect() = runBlocking {
        val base = "$a/".toHttpUrl()
        val credential = ServerCredential(base, firstToken)
        for (foreign in listOf("$b/".toHttpUrl(), base.newBuilder().port(443).build(),
            base.newBuilder().scheme("https").build(), "$a/other/".toHttpUrl())) {
            assertThrows(IllegalArgumentException::class.java) { serverApi(foreign, credential, client) }
        }
        redirectFrom = a
        val error = runCatching { serverApi(base, credential, client).serverInfo() }.exceptionOrNull() as? HttpException
        assertEquals(302, error?.code())
        error?.response()?.errorBody()?.close()
        assertEquals(listOf(Received("$a/v1/server-info", Auth.FIRST)), requests)
    }

    @Test
    fun blankPrimaryAuthenticatesBothBuiltInCandidatesAndPrefersTailscale() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs, builtIns)
            val probes = connections(store)
            assertEquals(tailscale, probes.ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$tailscale/v1/health", Auth.NONE), Received("$tailscale/v1/server-info", Auth.FIRST)), requests)

            requests.clear()
            unavailable = tailscale
            assertEquals(lan, probes.ensureConnection(false).connection?.address)
            val settings = store.settings.first()
            val base = requireNotNull(normalizedServerBase(settings.serverUrl))
            serverApi(base, settings.credential, client).watchlist()
            assertEquals(listOf(
                Received("$tailscale/v1/health", Auth.NONE),
                Received("$lan/v1/health", Auth.NONE),
                Received("$lan/v1/server-info", Auth.FIRST),
                Received("$lan/v1/watchlist", Auth.FIRST),
            ), requests)

            requests.clear()
            unavailable = ""
            assertEquals(tailscale, probes.ensureConnection(false).connection?.address)
            assertEquals(Auth.FIRST, requests.last().auth)
        }
    }

    @Test
    fun optionalTokenAllowsTestingAndConnectingToAnOpenWatchlist() = runBlocking {
        withPreferenceStore(file) { prefs ->
            restrictedServerInfo = a
            val store = store(prefs, BuiltInServers(emptyList(), ""))
            val probes = connections(store)
            val expected = listOf(
                Received("$a/v1/health", Auth.NONE),
                Received("$a/v1/server-info", Auth.NONE),
                Received("$a/v1/watchlist", Auth.NONE),
            )
            val result = probes.testConnection(requireNotNull(normalizedServerBase(a)), null)
            assertEquals(ServerInfo(), result.serverInfo)
            assertEquals(expected, requests)

            requests.clear()
            store.updateServerSettings(a, null)
            assertEquals(a, probes.ensureConnection(false).connection?.address)
            assertEquals(expected, requests)
        }
    }

    @Test
    fun missingTokenStillFailsWhenTheWatchlistAlsoRequiresAuthentication() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs, BuiltInServers(emptyList(), ""))
            val probes = connections(store)
            store.updateServerSettings(lan, null)
            val result = probes.ensureConnection(false)
            assertNull(result.connection)
            assertFalse(result.unauthorized)
            assertEquals(401, result.tokenlessRejection)
            assertEquals(listOf(
                Received("$lan/v1/health", Auth.NONE),
                Received("$lan/v1/server-info", Auth.NONE),
                Received("$lan/v1/watchlist", Auth.NONE),
            ), requests)
        }
    }

    @Test
    fun rejectedCredentialDoesNotFallBackToAnOpenWatchlist() = runBlocking {
        withPreferenceStore(file) { prefs ->
            restrictedServerInfo = a
            val store = store(prefs, BuiltInServers(emptyList(), ""))
            val probes = connections(store)
            val error = runCatching { probes.testConnection(requireNotNull(normalizedServerBase(a)), firstToken) }
                .exceptionOrNull() as? HttpException
            assertEquals(401, error?.code())
            error?.response()?.errorBody()?.close()
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE), Received("$a/v1/server-info", Auth.FIRST)), requests)
        }
    }

    @Test
    fun builtInTokenOnlyGoesToPackagedBasesAndDoesNotFollowRedirects() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs, BuiltInServers(listOf(a, tailscale, lan), firstToken))
            val probes = connections(store)
            probes.testConnection(requireNotNull(normalizedServerBase(a)), null)
            probes.testConnection(requireNotNull(normalizedServerBase(b)), null)
            probes.testConnection(requireNotNull(normalizedServerBase("$a/other")), null)
            assertEquals(listOf(Auth.FIRST, Auth.NONE, Auth.NONE), requests.filter { it.url.endsWith("/v1/server-info") }.map { it.auth })

            requests.clear()
            redirectFrom = a
            val error = runCatching { probes.testConnection(requireNotNull(normalizedServerBase(a)), null) }
                .exceptionOrNull() as? HttpException
            assertEquals(302, error?.code())
            error?.response()?.errorBody()?.close()
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE), Received("$a/v1/server-info", Auth.FIRST)), requests)
        }
    }

    @Test
    fun upgradeUnpinsRetiredTunnelAndRecoversFromAnEmptyToken() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[longPreferencesKey("server_config_revision")] = 1L
                it[stringPreferencesKey("server_url")] = retiredTunnel
                it[stringPreferencesKey("manual_server_url")] = "$retiredTunnel/"
                it[stringPreferencesKey("api_token")] = ""
                it[stringSetPreferencesKey("cached_server_urls")] = setOf(retiredTunnel)
            }
        }
        withPreferenceStore(file, listOf(LegacyServerSettingsMigration, RetiredTunnelSettingsMigration(builtIns))) { prefs ->
            val store = store(prefs, builtIns)
            val probes = connections(store)
            assertEquals("", store.settings.first().manualServerUrl)
            assertEquals("", store.settings.first().serverUrl)
            unavailable = tailscale
            assertEquals(lan, probes.ensureConnection(false).connection?.address)
            assertEquals(listOf(
                Received("$tailscale/v1/health", Auth.NONE),
                Received("$lan/v1/health", Auth.NONE),
                Received("$lan/v1/server-info", Auth.FIRST),
            ), requests)
        }
    }

    @Test
    fun anEmptySavedTokenDoesNotSuppressTheCurrentBuiltInToken() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[stringPreferencesKey("server_url")] = tailscale
                it[stringPreferencesKey("api_token")] = ""
            }
            val store = store(prefs, builtIns)
            assertEquals(tailscale, connections(store).ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$tailscale/v1/health", Auth.NONE), Received("$tailscale/v1/server-info", Auth.FIRST)), requests)
        }
    }

    @Test
    fun upgradePreservesACustomTunnelWithItsOwnCredential() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[longPreferencesKey("server_config_revision")] = 1L
                it[stringPreferencesKey("manual_server_url")] = retiredTunnel
                it[stringPreferencesKey("api_token")] = secondToken
                it[stringPreferencesKey("api_token_base_url")] = "$retiredTunnel/"
            }
        }
        withPreferenceStore(file, listOf(RetiredTunnelSettingsMigration(builtIns))) { prefs ->
            val store = store(prefs, builtIns)
            assertEquals(retiredTunnel, connections(store).ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$retiredTunnel/v1/health", Auth.NONE), Received("$retiredTunnel/v1/server-info", Auth.SECOND)), requests)
        }
    }

    @Test
    fun upgradeRestoresBuiltInTokenWhenTheSavedOwnerDoesNotMatchTheManualBuiltInAddress() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[stringPreferencesKey("manual_server_url")] = lan
                it[stringPreferencesKey("api_token")] = secondToken
                it[stringPreferencesKey("api_token_base_url")] = b
            }
            val store = store(prefs, builtIns)
            val probes = connections(store)
            assertEquals(lan, probes.ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$lan/v1/health", Auth.NONE), Received("$lan/v1/server-info", Auth.FIRST)), requests)

            store.updateServerSettings(lan, secondToken)
            probes.ensureConnection(false)
            assertEquals(Auth.SECOND, requests.last().auth)
            store.updateServerSettings(lan, "")
            assertEquals(401, probes.ensureConnection(false).tokenlessRejection)
            store.updateServerSettings("", null)
            assertEquals(tailscale, probes.ensureConnection(false).connection?.address)
            assertEquals(Auth.FIRST, requests.last().auth)
        }
    }

    @Test
    fun upgradeClearsAmbiguousGlobalTokenAndKeepsTheManualAddress() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[stringPreferencesKey("server_url")] = a
                it[stringPreferencesKey("manual_server_url")] = b
                it[stringPreferencesKey("api_token")] = secondToken
                it[stringSetPreferencesKey("cached_server_urls")] = setOf(a)
                it[stringPreferencesKey("last_connection_check")] =
                    wireJson.encodeToString(ServerDiagnostics(a, 10, "2026-11-24T00:00:00Z"))
            }
        }
        withPreferenceStore(file, listOf(LegacyServerSettingsMigration)) { prefs ->
            val store = store(prefs, BuiltInServers(listOf(a), firstToken))
            val options = store.connectionOptions()
            assertEquals(b, options.settings.serverUrl)
            assertNull(options.settings.credential)
            assertTrue(options.cachedAddresses.isEmpty())
            assertNull(store.connectionDiagnostics.first())
            assertEquals(b, connections(store).ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$b/v1/health", Auth.NONE), Received("$b/v1/server-info", Auth.NONE)), requests)
        }
    }

    @Test
    fun upgradePreservesConfirmedPairAndARejectedEditLeavesItIntact() = runBlocking {
        withPreferenceStore(file) { prefs ->
            prefs.edit {
                it[stringPreferencesKey("server_url")] = a
                it[stringPreferencesKey("manual_server_url")] = "$a/"
                it[stringPreferencesKey("api_token")] = firstToken
            }
        }
        withPreferenceStore(file, listOf(LegacyServerSettingsMigration)) { prefs ->
            val store = store(prefs)
            val error = runCatching { store.updateServerSettings("", secondToken) }.exceptionOrNull()
            assertTrue(error is DataUnavailableException)
            assertEquals(a, connections(store).ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$a/v1/health", Auth.NONE), Received("$a/v1/server-info", Auth.FIRST)), requests)
        }
    }

    @Test
    fun aStoredTokenWithAMismatchedOwnerIsNeverUsed() = runBlocking {
        withPreferenceStore(file) { prefs ->
            val store = store(prefs, BuiltInServers(listOf(a), firstToken))
            store.updateServerSettings(a, firstToken)
            prefs.edit { it[stringPreferencesKey("manual_server_url")] = b }
            assertNull(store.settings.first().credential)
            assertEquals(b, connections(store).ensureConnection(false).connection?.address)
            assertEquals(listOf(Received("$b/v1/health", Auth.NONE), Received("$b/v1/server-info", Auth.NONE)), requests)
        }
    }
}
