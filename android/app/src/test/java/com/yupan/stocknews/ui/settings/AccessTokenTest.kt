package com.yupan.stocknews.ui.settings

import com.yupan.stocknews.data.ServerDiagnostics
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AccessTokenTest {
    @Test
    fun statusTextExposedByTheSettingsLabelOnlyDependsOnPresence() {
        for (synthetic in listOf("ABCD", "synthetic-ending-9876")) {
            assertEquals("访问令牌：已设置", accessTokenStatus(synthetic.isNotBlank()))
        }
        assertEquals("访问令牌：未设置", accessTokenStatus(false))
    }

    @Test
    fun onlyAnExplicitReplacementChangesTheToken() {
        assertNull(accessTokenReplacement(null))
        assertNull(accessTokenReplacement(""))
        assertNull(accessTokenReplacement("  "))
        assertEquals("replacement", accessTokenReplacement(" replacement "))
    }

    @Test
    fun copiedDiagnosticsExcludeCredentialsAndFreeFormConnectionErrors() {
        val token = "private-token-1234"
        val report = connectionDiagnosticText(
            connectionDiagnosticRows(
                configuredAddress = "https://stock.example.test?token=$token",
                connection = ConnectionUiState(title = "访问失败：$token", details = listOf(token), error = true),
                diagnostics = ServerDiagnostics(
                    address = "https://user:$token@stock.example.test",
                    latencyMs = 14,
                    lastSuccessAt = "2026-01-01T00:00:00Z",
                    scorer = "codex",
                ),
            ),
        )

        assertTrue(report.contains("当前地址：未配置"))
        assertTrue(report.contains("健康检查延迟：14 ms · 上次成功"))
        assertTrue(report.contains("后端评分器：codex"))
        assertFalse(report.contains("上次成功地址"))
        assertFalse(report.contains(token))
    }
}
