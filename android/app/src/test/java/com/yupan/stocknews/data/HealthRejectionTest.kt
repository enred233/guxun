package com.yupan.stocknews.data

import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetSocketAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import java.util.UUID
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class HealthRejectionTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun onlyAuthenticatedProbeReportsTokenFailure() = runBlocking {
        withPreferenceStore(File(folder.root, "probe.preferences_pb")) { prefs ->
            val healthStatus = AtomicInteger(401)
            val verificationStatus = AtomicInteger(403)
            val authenticated = CopyOnWriteArrayList<Boolean>()
            val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
            server.createContext("/") { exchange ->
                val health = exchange.requestURI.path == "/v1/health"
                authenticated += exchange.requestHeaders.containsKey("X-Api-Token")
                val body = """{"status":"ok"}""".toByteArray()
                exchange.responseHeaders.add("Content-Type", "application/json")
                exchange.sendResponseHeaders(if (health) healthStatus.get() else verificationStatus.get(), body.size.toLong())
                exchange.responseBody.use { it.write(body) }
            }
            server.start()
            try {
                val address = "http://127.0.0.1:${server.address.port}/".toHttpUrl()
                val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
                store.updateServerSettings(address.toString(), UUID.randomUUID().toString())
                val probes = ServerConnections(store, OkHttpClient()) { true }
                for (status in listOf(401, 403)) {
                    healthStatus.set(status)
                    val failed = probes.ensureConnection(false)
                    assertFalse(failed.unauthorized)
                    assertEquals(status, failed.healthRejection)
                    val manual = runCatching { probes.testConnection(address, null) }.exceptionOrNull()
                    assertEquals(healthRejectionMessage(status), manual?.message)
                }
                healthStatus.set(200)
                val failed = probes.ensureConnection(false)
                assertNull(failed.healthRejection)
                assertTrue(failed.unauthorized)
                assertEquals(listOf(false, false, false, false, false, true), authenticated)

                store.updateServerSettings(address.toString(), "")
                for (status in listOf(401, 403)) {
                    authenticated.clear()
                    verificationStatus.set(status)
                    val tokenless = probes.ensureConnection(false)
                    assertFalse(tokenless.unauthorized)
                    assertEquals(status, tokenless.tokenlessRejection)
                    val manual = runCatching { probes.testConnection(address, null) }.exceptionOrNull()
                    assertEquals(tokenlessRejectionMessage(status), manual?.message)
                    // A tokenless 401 from server-info also tests the legacy watchlist endpoint.
                    assertEquals(List(if (status == 401) 6 else 4) { false }, authenticated)
                }
            } finally {
                server.stop(0)
            }
        }
    }
}
