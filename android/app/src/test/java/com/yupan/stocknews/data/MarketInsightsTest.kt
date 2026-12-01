package com.yupan.stocknews.data

import com.yupan.stocknews.ui.settings.updateDescriptions
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MarketInsightsTest {
    @Test fun onlyDisplaysMeasuredRatesWithEnoughSamples() {
        assertNull(SignalRecord(19, 1.0).hitPercent)
        assertEquals("样本还不够（19 条），积累中", SignalRecord(19, null).description())
        assertEquals(0, SignalRecord(20, 0.0).hitPercent)
        assertEquals("次日命中 62%（48 次）", SignalRecord(48, 0.62).description())
        assertNull(SignalRecord(48, null).description())
        assertNull(SignalRecord(48, 1.5).hitPercent)
    }

    @Test fun optionalFieldsCanBeAbsentOrIncomplete() {
        val info = wireJson.decodeFromString<ServerInfo>("""{"version":"old"}""")
        assertTrue(info.updateDescriptions().isEmpty())
        assertTrue(runCatching { wireJson.decodeFromString<SignalRecord>("""{"samples":10}""") }.isFailure)
        val index = wireJson.decodeFromString<MoodIndex>("""{"market":"HK","change_pct":null,"label":"恒指"}""")
        assertNull(index.changePct)
    }

    @Test fun completeAndPartialInsightResponsesStayDistinct() {
        val mood = """{"as_of":"today","score":10,"mood":"偏多","bullish":2,"bearish":1,"neutral":0,"headline":"利好偏多","markets":[],"top":[],"hot_sectors":[]}"""
        assertEquals("偏多", wireJson.decodeFromString<MarketMood>(mood).mood)
        val partialMood = JsonObject(wireJson.parseToJsonElement(mood).jsonObject - "markets")
        assertTrue(runCatching { wireJson.decodeFromJsonElement<MarketMood>(partialMood) }.isFailure)
        val summary = """{"samples":10,"hit_rate":null,"avg_next_day_pct":null}"""
        val stats = """{"overall":$summary,"by_market":{},"last_30d":$summary}"""
        assertEquals(10, wireJson.decodeFromString<SignalStats>(stats).overall.samples)
        val partialStats = JsonObject(wireJson.parseToJsonElement(stats).jsonObject - "by_market")
        assertTrue(runCatching { wireJson.decodeFromJsonElement<SignalStats>(partialStats) }.isFailure)
    }

    @Test fun intervalsAndSharesCanAppearIndependently() {
        val info = ServerInfo(ingestIntervals = mapOf("fast" to 60, "regular" to 90))
        assertEquals(listOf("新闻采集 · 快讯每 1 分钟 · 常规每 90 秒"), info.updateDescriptions())
        val counts = mapOf("kimi" to 21, "codex" to 8, "heuristic" to 1)
        assertEquals(listOf("近 6 小时评分 · Kimi 70% · Codex 27% · 规则 3%"), ServerInfo(scorerCounts6h = counts).updateDescriptions())
        assertEquals(
            listOf("近 6 小时评分 · OpenAI 80% · Codex 20%"),
            ServerInfo(scorerCounts6h = mapOf("openai" to 8, "codex" to 2)).updateDescriptions(),
        )
        assertEquals(listOf("近 6 小时暂无评分"), ServerInfo(scorerCounts6h = mapOf("kimi" to 0)).updateDescriptions())
    }
}
