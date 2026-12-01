package com.yupan.stocknews.ui

import com.yupan.stocknews.data.DataUnavailableException
import com.yupan.stocknews.data.withServer
import java.io.IOException
import java.net.SocketTimeoutException
import org.junit.Assert.assertEquals
import org.junit.Test

class ConnectionErrorTest {
    @Test fun explainsHttpFailuresThroughRepositoryWrapper() {
        val cases = mapOf(401 to "访问令牌无效或未填写。", 403 to "访问令牌无效或未填写。", 502 to "服务器内部错误。")
        for ((status, message) in cases) {
            withServer({ _, _ -> status to "{}" }) { api ->
                val cause = runCatching { api.health() }.exceptionOrNull()
                assertEquals(message, connectionError(DataUnavailableException("请求失败", cause)))
            }
        }
    }

    @Test fun explainsTransportAndPreservesValidationErrors() {
        for (cause in listOf(IOException(), SocketTimeoutException())) {
            assertEquals("无法连接服务器，请检查地址、局域网或 Tailscale。",
                connectionError(DataUnavailableException("请求失败", cause)))
        }
        for (message in listOf("请先允许局域网访问。", "请输入完整的 HTTP 或 HTTPS 地址。")) {
            assertEquals(message, connectionError(DataUnavailableException(message), "重试"))
        }
    }
}
