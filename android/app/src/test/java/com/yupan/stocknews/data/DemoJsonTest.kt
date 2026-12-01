package com.yupan.stocknews.data

import java.io.File
import java.time.Instant
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DemoJsonTest {
    @Test
    fun hotPageKeepsServerOrderThroughLiveAndCachedFiltering() {
        val regular = asset<NewsListResponse>("news").items.first()
        val published = Instant.parse(regular.publishedAt)
        val firstTen = (1..10).map {
            regular.copy(id = "news-$it", impactScore = 61.0 - it, publishedAt = published.plusSeconds(it.toLong()).toString())
        }
        val post = withSourceMetadata("source_type" to JsonPrimitive("community")).copy(
            id = "single-source", sourceName = "V2EX", impactScore = 100.0, relatedSources = emptyList(),
        )
        val live = NewsListResponse(firstTen + post)
        val cached = CachedNewsPage(live, regular.publishedAt)
        val restored = wireJson.decodeFromString<CachedNewsPage>(wireJson.encodeToString(cached))
        for (page in listOf(live, restored.response)) {
            assertEquals(firstTen + post, NewsFilter().matchingItems(page.items, null))
            assertEquals(firstTen + post, NewsFilter(sort = "time").matchingItems(page.items, null))
            assertEquals(firstTen, NewsFilter(includeRumors = false).matchingItems(page.items, null))
        }
    }

    @Test
    fun rumorOnlyIncludesOfficialVerdictsAndComposesWithMarketWatchlistAndCachedOrder() {
        val regular = asset<NewsListResponse>("news").items.first().copy(id = "regular", isRumor = false)
        val rumor = regular.copy(id = "rumor", isRumor = true, instruments = listOf(NewsInstrumentRef("AAPL.US", market = Market.US)))
        val otherMarket = rumor.copy(id = "other-market", instruments = listOf(NewsInstrumentRef("00700.HK", market = Market.HK)))
        val otherStock = rumor.copy(id = "other-stock", instruments = listOf(NewsInstrumentRef("MSFT.US", market = Market.US)))
        val community = withSourceMetadata("source_type" to JsonPrimitive("community")).copy(id = "community", isRumor = false)
        val confirmed = rumor.copy(id = "official-confirmation", isRumor = false, rumorStatus = "confirmed")
        val denied = otherStock.copy(id = "official-denial", isRumor = false, rumorStatus = "denied")
        val page = NewsListResponse(listOf(confirmed, regular, otherMarket, community, denied, otherStock, rumor), nextCursor = "p2")
        val cached = wireJson.decodeFromString<NewsListResponse>(wireJson.encodeToString(page))
        val filter = NewsFilter(onlyRumors = true)
        assertEquals(NewsFilter().cacheKey(), filter.cacheKey())
        for (source in listOf(page, cached)) {
            val filtered = filter.matchingItems(source.items, null)
            assertEquals(listOf(confirmed, otherMarket, denied, otherStock, rumor), filtered)
            assertEquals(listOf("传闻已证实", "已辟谣"), filtered.mapNotNull { it.resolution?.label })
            assertEquals(listOf(confirmed, rumor), filter.copy(market = Market.US, watchlistOnly = true)
                .matchingItems(source.items, setOf("AAPL.US", "00700.HK")))
            assertTrue(filter.matchingItems(listOf(community, regular), null).isEmpty())
        }
    }

    @Test
    fun decodesStrictV020NewsSamples() {
        val news = asset<NewsListResponse>("news")
        assertEquals(Signal.POSITIVE, news.items.first().signal)
        assertNotNull(news.items.first().titleOriginal)
        assertEquals(86.0, news.items.first().impactScore, 0.0)
        assertEquals(setOf(Signal.POSITIVE, Signal.NEGATIVE, Signal.NEUTRAL), news.items.map { it.signal }.toSet())
        val rumor = news.items.single { it.isRumor }
        assertEquals(VerificationStatus.UNVERIFIED, rumor.verificationStatus)
        assertTrue(rumor.isCommunity)
        assertEquals(35, rumor.credibility)
        assertTrue(rumor.sourceUrl?.startsWith("https://") == true)
        assertTrue(!rumor.author.isNullOrBlank())
        assertNotNull(rumor.scoreBreakdown)
        assertNull(rumor.scoreBreakdown?.reaction)
        assertNull(rumor.scoredAt)
        assertEquals(rumor, Json.decodeFromString<NewsItem>(Json.encodeToString(rumor)))
    }

    @Test
    fun missingOrPartialTrackRecordKeepsTheArticleReadable() {
        fun record(json: String) = withSourceMetadata("track_record" to wireJson.parseToJsonElement(json)).trackRecord
        assertNull(withSourceMetadata().trackRecord)
        assertNull(record("null"))
        assertNull(record("""{"hit_rate":0.62}"""))
        assertNull(record("""{"samples":48}"""))
        assertEquals(62, record("""{"samples":48,"hit_rate":0.62}""")?.hitPercent)
    }

    @Test
    fun mainlandAccessIsOptionalOnNewsAndInstruments() {
        val stock = asset<InstrumentListResponse>("instruments").items.first()
        val payload = wireJson.encodeToJsonElement(stock).jsonObject
        fun onStock(access: JsonElement) = wireJson.decodeFromJsonElement<Instrument>(
            JsonObject(payload + ("cn_access" to access)),
        ).cnAccess

        assertNull(withSourceMetadata().cnAccess)
        assertNull(stock.cnAccess)
        assertNull(withSourceMetadata("cn_access" to JsonNull).cnAccess)
        assertNull(onStock(JsonNull))
        val access = wireJson.parseToJsonElement("""
            {"route":"QDII","note":"可看 QDII ETF","future_field":true,"proxies":[
                {"instrument_id":"513100.SH","symbol":"513100","name_zh":"纳指ETF","why":"跟踪纳指100","future":17}
            ]}
        """)
        val decoded = withSourceMetadata("cn_access" to access).cnAccess!!
        assertEquals(onStock(access), decoded)
        assertTrue(decoded.showInDetails)
        assertEquals(listOf(CnProxy("513100.SH", "513100", "纳指ETF", "跟踪纳指100")), decoded.proxies)
        val empty = wireJson.parseToJsonElement("""{"route":"NONE","note":"不在港股通","proxies":[]}""")
        assertTrue(onStock(empty)!!.proxies.isEmpty())
        assertTrue(withSourceMetadata("cn_access" to empty).cnAccess!!.showInDetails)
    }

    @Test
    fun onlyShowsActionableMainlandAccessNotes() {
        for (note in listOf("A股可直接买", "主板无门槛")) assertFalse(CnAccess("A", note).showInDetails)
        for (board in listOf("创业板", "科创板", "北交所")) assertTrue(CnAccess("A", "$board，需开通权限").showInDetails)
        assertTrue(CnAccess("HK_CONNECT", "港股通需50万").showInDetails)
        assertFalse(CnAccess("QDII", "").showInDetails)
        assertFalse(CnAccess("FUTURE", "其他").showInDetails)
    }

    @Test
    fun explicitCommunitySourceIsUnverifiedWithoutLegacyRumorFlag() {
        for (type in listOf("community", "social")) {
            val item = withSourceMetadata("source_type" to JsonPrimitive(type))
            assertTrue(item.isCommunity)
            assertTrue(item.unverified)
            assertFalse(item.isRumor)
        }
    }

    @Test
    fun olderBackendRedditRumorUsesCommunityLabelAndServerDisplayName() {
        val item = withSourceMetadata(
            "source_name" to JsonPrimitive("Reddit r/stocks"),
            "source_display" to JsonPrimitive("Reddit"),
            "is_rumor" to JsonPrimitive(true),
        )
        assertTrue(item.isCommunity)
        assertEquals("Reddit", item.sourceDisplay)
        assertFalse(withSourceMetadata("source_name" to JsonPrimitive("Reddit r/stocks")).unverified)
    }

    @Test
    fun optionalSourceMetadataToleratesNullUnknownValuesAndObjects() {
        for (type in listOf(JsonNull, JsonPrimitive("future"), JsonObject(emptyMap()))) {
            val item = withSourceMetadata(
                "source_type" to type,
                "source_display" to JsonPrimitive(false),
            )
            assertFalse(item.isCommunity)
            assertFalse(item.unverified)
            assertNull(item.sourceDisplay)
        }
        val legacyRumor = withSourceMetadata("is_rumor" to JsonPrimitive(true))
        assertFalse(legacyRumor.isCommunity)
        assertTrue(legacyRumor.unverified)
    }

    @Test
    fun decodesOptionalScoringMetadataWithOtherFutureFields() {
        val response = """
            {"items":[{
                "id":"news-1", "title":"订单更新", "source_name":"示例", "published_at":"2026-11-25T01:00:00Z",
                "is_rumor":false, "verification_status":"news", "impact_score":62, "signal":"观望",
                "reason":"订单变化因标的而异。", "scored_at":"2026-11-25T01:05:00Z", "future_field":true,
                "instruments":[
                    {"instrument_id":"NVDA.US","signal":"利好"},
                    {"instrument_id":"AMD.US","signal":"利空"},
                    {"instrument_id":"TSLA.US","signal":"观望"},
                    {"instrument_id":"INTC.US","signal":"未来值"},
                    {"instrument_id":"AVGO.US"}
                ]
            }]}
        """.trimIndent()
        val decoded = wireJson.decodeFromString<NewsListResponse>(response)
        val item = decoded.items.single()
        assertEquals("2026-11-25T01:05:00Z", item.scoredAt)
        assertEquals(
            listOf(Signal.POSITIVE, Signal.NEGATIVE, Signal.NEUTRAL, null, null),
            item.instruments.map { it.signal },
        )
        assertEquals(decoded, wireJson.decodeFromString<NewsListResponse>(wireJson.encodeToString(decoded)))
    }

    @Test
    fun allMarketsAndRangesUseContractFieldsAndConsistentIds() {
        val instruments = asset<InstrumentListResponse>("instruments").items
        val quotes = asset<QuoteListResponse>("quotes").items.associateBy(Quote::instrumentId)
        val histories = asset<List<PriceHistory>>("history").groupBy(PriceHistory::instrumentId)
        val markets = asset<MarketStatusResponse>("market-status").markets
        assertEquals(Market.entries.toSet(), markets.map { it.market }.toSet())
        assertEquals(instruments.map { it.id }.toSet(), quotes.keys)
        assertEquals(instruments.map { it.id }.toSet(), histories.keys)
        instruments.forEach { instrument ->
            assertTrue(instrument.tradableForMainland)
            if (instrument.market == Market.HK) assertEquals(true, instrument.hkStockConnect)
            val quote = quotes.getValue(instrument.id)
            assertEquals(instrument.currency, quote.currency)
            val ranges = histories.getValue(instrument.id)
            assertEquals(setOf("1d", "5d", "1m", "6m", "1y"), ranges.map { it.range }.toSet())
            ranges.forEach { history ->
                assertEquals(instrument.currency, history.currency)
                assertEquals(quote.last, history.points.last().p)
                val times = history.points.map { Instant.parse(it.t) }
                assertTrue(times.zipWithNext().all { (first, second) -> first < second })
            }
            assertEquals(quote.prevClose, ranges.single { it.range == "1d" }.prevClose)
        }
    }

    private inline fun <reified T> asset(name: String): T {
        val path = "src/main/assets/demo/$name.json"
        val file = listOf(File(path), File("app/$path"), File("android/app/$path")).first(File::isFile)
        return Json.decodeFromString(file.readText())
    }

    private fun withSourceMetadata(vararg metadata: Pair<String, JsonElement>): NewsItem {
        val item = asset<NewsListResponse>("news").items.first()
        val payload = wireJson.encodeToJsonElement(item).jsonObject
        return wireJson.decodeFromJsonElement(JsonObject(payload + metadata))
    }
}
