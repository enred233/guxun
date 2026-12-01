package com.yupan.stocknews.data

import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.HttpException
import retrofit2.Response
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.Headers
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

internal val wireJson = Json { ignoreUnknownKeys = true }

internal val stockConverter = wireJson.asConverterFactory("application/json".toMediaType())

internal interface StockApi {
    @GET("v1/health")
    suspend fun health(): HealthResponse

    @GET("v1/server-info")
    suspend fun serverInfo(): ServerInfo

    @GET("v1/diagnostics")
    @Headers("Cache-Control: no-cache")
    suspend fun diagnostics(): BackendDiagnostics

    @GET("v1/market-status")
    suspend fun marketStatus(): MarketStatusResponse

    @GET("v1/digest")
    suspend fun digest(@Query("kind") kind: String, @Query("market") market: Market): MarketDigest

    @GET("v1/market-overview")
    suspend fun marketOverview(): MarketOverviewResponse

    @GET("v1/market-mood")
    suspend fun marketMood(): MarketMood

    @GET("v1/signal-stats")
    suspend fun signalStats(@Query("min_impact") minImpact: Int): SignalStats

    @GET("v1/instruments")
    suspend fun instruments(@Query("q") query: String, @Query("limit") limit: Int): InstrumentListResponse

    @GET("v1/instruments/{instrument_id}")
    suspend fun instrument(@Path("instrument_id") instrumentId: String): Instrument

    @GET("v1/watchlist")
    suspend fun watchlist(): WatchlistResponse

    @POST("v1/watchlist/import")
    suspend fun importWatchlist(@Body request: WatchlistBatchRequest): Response<WatchlistBatchResponse>

    @POST("v1/watchlist/items")
    suspend fun addWatchlistItem(@Body item: AddWatchlistItemRequest): Response<WatchlistItem>

    @DELETE("v1/watchlist/items/{instrument_id}")
    suspend fun removeWatchlistItem(@Path("instrument_id") instrumentId: String): Response<Unit>

    @GET("v1/quotes")
    @Headers("Cache-Control: no-cache")
    suspend fun quotes(@Query("instrument_ids") instrumentIds: String): QuoteListResponse

    @GET("v1/quotes/sparklines")
    suspend fun sparklines(@Query("ids") ids: String): Response<SparklineResponse>

    @GET("v1/quotes/{instrument_id}/history")
    suspend fun history(
        @Path("instrument_id") instrumentId: String,
        @Query("range") range: String,
    ): PriceHistory

    @GET("v1/news")
    suspend fun news(
        @Query("market") market: Market?,
        @Query("instrument_id") instrumentId: String?,
        @Query("watchlist_only") watchlistOnly: Boolean,
        @Query("include_rumors") includeRumors: Boolean,
        @Query("sort") sort: String,
        @Query("limit") limit: Int,
        @Query("cursor") cursor: String?,
        @Query("hours") hours: Int? = null,
    ): NewsListResponse

    @GET("v1/news/alerts")
    suspend fun alerts(
        @Query("since") since: String,
        @Query("min_impact") minImpact: Int,
        @Query("watchlist_only") watchlistOnly: Boolean,
        @Query("cursor") cursor: String?,
    ): NewsListResponse

    @GET("v1/news/{news_id}")
    suspend fun newsDetail(@Path("news_id") newsId: String): NewsItem
}

internal const val SPARKLINE_BATCH_SIZE = 30

// The server can spend six seconds collecting a partial batch before sending its response.
internal fun OkHttpClient.forSparklines(): OkHttpClient = newBuilder()
    .callTimeout(10, TimeUnit.SECONDS)
    .readTimeout(10, TimeUnit.SECONDS)
    .build()

// A missing endpoint invalidates every cached chart for this server, including other batches.
internal suspend fun StockApi.fetchSparklines(ids: List<String>): List<QuoteSparkline>? {
    val response = sparklines(ids.joinToString(","))
    if (response.code() == 404) {
        response.errorBody()?.close()
        return null
    }
    if (!response.isSuccessful) throw HttpException(response)
    return response.body()?.items.orEmpty().filter {
        it.instrumentId in ids && it.points.isNotEmpty() && it.points.all(Double::isFinite)
    }
}
