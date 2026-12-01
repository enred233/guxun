package com.yupan.stocknews.ui

import com.yupan.stocknews.data.withServer
import java.util.concurrent.atomic.AtomicInteger
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class WatchlistSyncTest {
    @Test fun aRejectedWatchlistRequestReportsTheFailureUntilSyncSucceeds() {
        val status = AtomicInteger(403)
        withServer({ _, _ -> status.get() to """{"items":[]}""" }) { api ->
            suspend fun sync() = attempt {
                api.watchlist()
                Unit
            }
            val initial = WatchlistUiState(statusMessage = "服务器暂不可用 · 腾讯行情")
            val failed = initial.withSyncResult(sync())
            assertEquals("自选同步失败 · 服务器拒绝访问，请检查访问令牌。", failed.syncError)
            assertEquals(initial.statusMessage, failed.statusMessage)
            status.set(200)
            assertNull(failed.withSyncResult(sync()).syncError)
        }
    }
}
