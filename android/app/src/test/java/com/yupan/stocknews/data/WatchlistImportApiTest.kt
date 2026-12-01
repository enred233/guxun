package com.yupan.stocknews.data

import java.io.File
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeout
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class WatchlistImportApiTest {
    @get:Rule val folder = TemporaryFolder()

    private fun stock(symbol: String) =
        Instrument("$symbol.US", Market.US, "NASDAQ", symbol, Currency.USD, true)

    private fun plan(stocks: List<Instrument>) = parseWatchlistImport(exportWatchlist(stocks))
    private fun row(stock: Instrument) = WatchlistItem(stock.id, "2026-12-01T00:00:00Z", stock)

    private fun api(respond: (Request) -> Pair<Int, String>): StockApi {
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val (code, json) = respond(request)
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).message("test").code(code)
                .header("Retry-After", "75").body(json.toResponseBody("application/json".toMediaType())).build()
        }.build()
        return serverApi("https://example.test/".toHttpUrl(), null, client)
    }

    @Test fun restoresCachedStockMissingFromTheSelectedServer() = runBlocking {
        withPreferenceStore(File(folder.root, "stale.preferences_pb")) { prefs ->
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            store.updateServerSettings("https://example.test", null)
            val expected = store.settings.first()
            val cached = stock("ONE")
            store.addWatchlistItems(listOf(cached), expected = expected, syncedRevisions = emptySet())
            val remote = mutableSetOf<String>()
            val server = api { request ->
                val json = Buffer().also { request.body!!.writeTo(it) }.readUtf8()
                val id = wireJson.decodeFromString<WatchlistBatchRequest>(json).items.single().instrumentId
                val added = if (remote.add(id)) 1 else 0
                200 to wireJson.encodeToString(WatchlistBatchResponse(added, 1 - added, emptyList(), listOf(row(cached))))
            }
            val backup = exportWatchlist(store.watchlist.first())
            val mutex = Mutex()
            assertEquals(WatchlistImportResult(1, 0, 0), server.restoreWatchlist(backup, store, expected, mutex))
            assertEquals(setOf(cached.id), remote)
            assertEquals(WatchlistImportResult(0, 1, 0), server.restoreWatchlist(backup, store, expected, mutex))
        }
    }

    @Test fun syncCanAcquireMutexWhileImportWaitsAndImportReacquiresItToRetry() = runBlocking {
        withPreferenceStore(File(folder.root, "retry.preferences_pb")) { prefs ->
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            val expected = store.settings.first()
            val item = stock("ONE")
            val synced = stock("TWO")
            val mutex = Mutex()
            val waiting = CompletableDeferred<Long>()
            val resume = CompletableDeferred<Unit>()
            val lockedDuringCall = mutableListOf<Boolean>()
            val server = api {
                lockedDuringCall += mutex.isLocked
                if (lockedDuringCall.size == 1) 429 to "{}" else 200 to wireJson.encodeToString(
                    WatchlistBatchResponse(1, 0, emptyList(), listOf(row(item))))
            }
            val result = async {
                server.restoreWatchlist(exportWatchlist(listOf(item)), store, expected, mutex) {
                    waiting.complete(it)
                    resume.await()
                }
            }
            withTimeout(5_000) {
                assertEquals(75_000L, waiting.await())
                mutex.withLock {
                    store.addWatchlist(synced, null)
                    val addition = store.pendingChanges().single()
                    assertEquals(synced.id, addition.instrumentId)
                    store.reconcileWatchlist(expected, listOf(synced), setOf(addition.revision))
                }
                resume.complete(Unit)
                assertEquals(WatchlistImportResult(1, 0, 0), result.await())
            }
            assertEquals(listOf(true, true), lockedDuringCall)
            assertEquals(listOf(synced, item), store.watchlist.first())
            assertTrue(store.pendingChanges().isEmpty())
            assertFalse(mutex.isLocked)
        }
    }

    @Test fun retryAbortsAfterSettingsChangeOrAcknowledgedRemoval() = runBlocking {
        for (changeServer in listOf(true, false)) {
            withPreferenceStore(File(folder.root, "guard-$changeServer.preferences_pb")) { prefs ->
                val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
                val expected = store.settings.first()
                val item = stock("ONE")
                store.addWatchlistItems(listOf(item), expected = expected, syncedRevisions = emptySet())
                val mutex = Mutex()
                var calls = 0
                val server = api {
                    if (++calls == 1) 429 to "{}" else 200 to wireJson.encodeToString(
                        WatchlistBatchResponse(1, 0, emptyList(), listOf(row(item))))
                }
                val error = runCatching {
                    server.restoreWatchlist(exportWatchlist(listOf(item)), store, expected, mutex) {
                        withTimeout(5_000) {
                            mutex.withLock {
                                if (changeServer) store.setDemoMode(true) else {
                                    store.removeWatchlist(item.id)
                                    val removal = store.pendingChanges().single()
                                    store.reconcileWatchlist(expected, emptyList(), setOf(removal.revision))
                                }
                            }
                        }
                    }
                }.exceptionOrNull()
                assertTrue(error is DataUnavailableException)
                assertEquals(1, calls)
                assertFalse(mutex.isLocked)
            }
        }
    }

    @Test fun cancelledBackoffLeavesAnotherMutexOwnerAlone() = runBlocking {
        withPreferenceStore(File(folder.root, "cancel.preferences_pb")) { prefs ->
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            val expected = store.settings.first()
            val mutex = Mutex()
            val waiting = CompletableDeferred<Unit>()
            val result = async {
                api { 429 to "{}" }.restoreWatchlist(exportWatchlist(listOf(stock("ONE"))), store, expected, mutex) {
                    waiting.complete(Unit)
                    awaitCancellation()
                }
            }
            withTimeout(5_000) {
                waiting.await()
                mutex.withLock {
                    result.cancelAndJoin()
                    assertTrue(mutex.isLocked)
                }
            }
            assertFalse(mutex.isLocked)
        }
    }

    @Test fun usesOneBatchFor121IdsAndSavesCatalogItems() = runBlocking {
        val stocks = (1..121).map { stock("S$it") }
        var calls = 0
        val api = api { request ->
            assertEquals("/v1/watchlist/import", request.url.encodedPath)
            assertEquals("POST", request.method)
            val json = Buffer().also { request.body!!.writeTo(it) }.readUtf8()
            assertEquals(stocks.map { it.id }, wireJson.decodeFromString<WatchlistBatchRequest>(json).items.map { it.instrumentId })
            calls++
            200 to wireJson.encodeToString(WatchlistBatchResponse(119, 1,
                listOf(InvalidWatchlistItem(stocks.last().id, "not_found")), stocks.dropLast(1).map(::row)))
        }
        val saved = mutableListOf<Instrument>()
        assertEquals(WatchlistImportResult(119, 1, 1), api.mergeWatchlist(plan(stocks), {}, { saved.addAll(it) }))
        assertEquals(stocks.dropLast(1), saved)
        assertEquals(1, calls)
    }

    @Test fun retriesRateLimitedBatchWithoutFallingBack() = runBlocking {
        val stock = stock("ONE")
        val paths = mutableListOf<String>()
        val waits = mutableListOf<Long>()
        val api = api { request ->
            paths += request.url.encodedPath
            if (paths.size == 1) 429 to "{}" else 200 to wireJson.encodeToString(
                WatchlistBatchResponse(1, 0, emptyList(), listOf(row(stock))))
        }
        val result = api.mergeWatchlist(plan(listOf(stock)), {}, {}, { waits += it })
        assertEquals(WatchlistImportResult(1, 0, 0), result)
        assertEquals(listOf("/v1/watchlist/import", "/v1/watchlist/import"), paths)
        assertEquals(listOf(75_000L), waits)
    }

    @Test fun legacyFallbackSavesEachSuccessAndRetriesOnlyCurrentId() = runBlocking {
        val stocks = listOf(stock("ONE"), stock("TWO"), stock("THREE"))
        val adds = mutableListOf<String>()
        val saved = mutableListOf<Instrument>()
        val waits = mutableListOf<Long>()
        val api = api { request ->
            when (request.url.encodedPath) {
                "/v1/watchlist/import" -> 404 to "{}"
                "/v1/watchlist/items" -> {
                    val json = Buffer().also { request.body!!.writeTo(it) }.readUtf8()
                    adds += wireJson.decodeFromString<AddWatchlistItemRequest>(json).instrumentId
                    when (adds.size) {
                        1 -> 201 to wireJson.encodeToString(row(stocks.first()))
                        2 -> 429 to "{}"
                        3 -> 409 to "{}"
                        else -> 422 to "{}"
                    }
                }
                "/v1/instruments/TWO.US" -> 200 to wireJson.encodeToString(stocks[1])
                else -> error("Unexpected request")
            }
        }
        val result = api.mergeWatchlist(plan(stocks), {}, { saved.addAll(it) }, {
            assertEquals(stocks.take(1), saved)
            waits += it
        })
        assertEquals(WatchlistImportResult(1, 1, 1), result)
        assertEquals(listOf("ONE.US", "TWO.US", "TWO.US", "THREE.US"), adds)
        assertEquals(listOf(75_000L), waits)
        assertEquals(stocks.take(2), saved)
    }
}
