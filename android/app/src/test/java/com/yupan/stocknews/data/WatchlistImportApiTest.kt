package com.yupan.stocknews.data

import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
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
            assertEquals(WatchlistImportResult(1, 0, 0), server.restoreWatchlist(backup, store, expected))
            assertEquals(setOf(cached.id), remote)
            assertEquals(WatchlistImportResult(0, 1, 0), server.restoreWatchlist(backup, store, expected))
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
