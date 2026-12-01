package com.yupan.stocknews.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class SourceHealthTest {
    @Test
    fun countsCurrentStatusesAndGroupsCollectors() {
        val json = """
            {"sources":{
                "财联社电报":{"status":"ok","last_success_at":"2026-11-25T08:00:00+08:00"},
                "CNBC Technology":{"status":"degraded","consecutive_failures":3},
                "Reddit r/stocks":{"status":"down","last_error":"failure at https://internal.example/debug"},
                "yahoo_quotes":{"status":"cooling","cooldown_until":"2026-11-25T09:00:00Z"},
                "Google News 港股:1":{"status":"ok"}
            }}
        """.trimIndent()
        val sources = wireJson.decodeFromString<ServerInfo>(json).sources!!
        assertEquals("2026-11-25T08:00:00+08:00", sources.getValue("财联社电报").lastSuccessAt)
        assertEquals(3, sources.getValue("CNBC Technology").consecutiveFailures)
        assertEquals("2026-11-25T09:00:00Z", sources.getValue("yahoo_quotes").cooldownUntil)
        assertEquals(SourceState.COOLING, sources.getValue("yahoo_quotes").state)
        assertEquals("数据源 2 正常 · 1 降级 · 2 不可用", sourceHealthSummary(sources.values))
        assertFalse(sourceHealthSummary(sources.values).contains("https://"))
        assertEquals(listOf(SourceGroup.FLASH, SourceGroup.NEWS, SourceGroup.COMMUNITY, SourceGroup.MARKET, SourceGroup.NEWS),
            sources.keys.map(::sourceGroup))
    }

    @Test
    fun legacySuccessTimeAndLifetimeErrorsDoNotEstablishCurrentHealth() {
        val info = wireJson.decodeFromString<ServerInfo>("""
            {"version":"0.2","sources":{"old":{"last_success_at":null,"error_count":100},
                "older":{"last_success_at":"2026-11-24T00:00:00Z","error_count":3},"future":{"status":"paused"}}}
        """)
        val sources = info.sources.orEmpty()
        assertEquals(100, sources.getValue("old").errorCount)
        assertEquals("数据源 3 状态未知", sourceHealthSummary(sources.values))
        assertEquals("数据源 1 正常 · 0 降级 · 0 不可用 · 3 状态未知", sourceHealthSummary(sources.values + SourceHealth(status = "ok")))
        for (json in listOf("{}", """{"sources":null}""", """{"sources":{}}""")) {
            assertEquals("暂无数据源状态", sourceHealthSummary(wireJson.decodeFromString<ServerInfo>(json).sources.orEmpty().values))
        }
    }
}
