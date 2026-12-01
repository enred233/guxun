package com.yupan.stocknews.data

import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import retrofit2.HttpException

class BackendDiagnosticsTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun sameAddressReconnectRefreshesAboutAndLegacyDiagnostics() = runBlocking {
        withPreferenceStore(File(folder.root, "reconnect.preferences_pb")) { prefs ->
            val address = "https://example.test/".toHttpUrl()
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            store.updateServerSettings(address.toString(), null)
            var version = "1"
            var online = true
            val client = OkHttpClient.Builder().addInterceptor { chain ->
                val request = chain.request()
                val (code, json) = when {
                    !online -> 503 to "{}"
                    request.url.encodedPath == "/v1/health" -> 200 to """{"status":"ok"}"""
                    request.url.encodedPath == "/v1/server-info" -> 200 to """{"version":"$version"}"""
                    else -> 404 to "{}"
                }
                Response.Builder().request(request).protocol(Protocol.HTTP_1_1).message("test").code(code)
                    .body(json.toResponseBody("application/json".toMediaType())).build()
            }.build()
            val probes = ServerConnections(store, client) { true }
            val api = serverApi(address, null, client)
            for (generation in 1L..2L) {
                assertEquals("https://example.test", probes.ensureConnection(false).connection?.address)
                assertEquals(generation, store.connectionDiagnostics.first()?.generation)
                assertEquals(version, api.serverInfo().version)
                assertEquals(version, api.fetchDiagnostics().legacyInfo?.version)
                online = false
                assertNull(probes.ensureConnection(false).connection)
                assertEquals(generation, store.connectionDiagnostics.first()?.generation)
                online = true
                version = "2"
            }
        }
    }

    @Test fun readsLiveStatusAndIgnoresFutureFields() {
        val json = """{
            "version":"1.0","token_configured":true,"extra":{},
            "scorer":{"preferred_provider":"openai","active_provider":"heuristic","model":"example",
                      "api_key_configured":true,"monthly_usage_usd":1.25,"monthly_budget_usd":10},
            "sources":{"enabled_news_sources":["desk","new"],"health":{"desk":{"status":"ok"},"quotes":{"status":"down"}}},
            "storage":{"unscored_news_count":2,"wal_size_bytes":4096,"shm_size_bytes":32768}
        }"""
        withServer({ path, _ -> if (path == "/v1/diagnostics") 200 to json else 404 to "{}" }) { api ->
            val data = requireNotNull(api.fetchDiagnostics().diagnostics)
            assertEquals("1.0", data.version)
            assertEquals(true, data.tokenConfigured)
            assertEquals("example", data.scorer.model)
            assertEquals(1.25, data.scorer.usageUsd)
            assertEquals(10.0, data.scorer.budgetUsd)
            assertEquals("数据源 1 正常 · 0 降级 · 0 不可用 · 1 状态未知", data.sources.newsSummary())
            assertEquals(4096L, data.storage.walSizeBytes)
            assertEquals(32768L, data.storage.shmSizeBytes)
            assertEquals(2L, data.storage.unscored)
        }
    }

    @Test fun acceptsMissingSectionsAndOlderStorage() {
        assertEquals(BackendDiagnostics(), wireJson.decodeFromString<BackendDiagnostics>("{}"))
        val old = wireJson.decodeFromString<BackendDiagnostics>("""{"storage":{"db_size_bytes":512}}""")
        assertNull(old.storage.walSizeBytes)
        assertNull(old.scorer.apiKeyConfigured)
    }

    @Test fun refreshRecoversLegacyInfoAfterAnOfflineAttempt() {
        var online = false
        var version = "legacy-1"
        withServer({ path, _ -> when {
            !online -> 503 to "{}"
            path == "/v1/server-info" -> 200 to """{"version":"$version","scorer":"heuristic"}"""
            else -> 404 to "{}"
        } }) { api ->
            val failure = runCatching { api.fetchDiagnostics() }.exceptionOrNull() as HttpException
            assertEquals(503, failure.code())
            failure.response()?.errorBody()?.close()
            online = true
            assertEquals("legacy-1", api.fetchDiagnostics().legacyInfo?.version)
            version = "legacy-2"
            val refreshed = api.fetchDiagnostics()
            assertNull(refreshed.diagnostics)
            assertEquals("legacy-2", refreshed.legacyInfo?.version)
            assertEquals("heuristic", refreshed.legacyInfo?.scorer)
        }
    }

    @Test fun onlyMissingEndpointReturnsUnsupported() {
        withServer({ _, _ -> 404 to "{}" }) { api -> assertEquals(ServerStatus(), api.fetchDiagnostics()) }
        for (status in listOf(401, 403, 503)) {
            withServer({ _, _ -> status to "{}" }) { api ->
                val error = runCatching { api.fetchDiagnostics() }.exceptionOrNull() as HttpException
                assertEquals(status, error.code())
                error.response()?.errorBody()?.close()
            }
        }
    }
}
