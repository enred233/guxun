package com.yupan.stocknews.ui

import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.PricePoint
import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class StockHistoryStateTest {
    @Test fun failedRequestsKeepTheLastChartAndSuccessfulRetryClearsTheError() {
        val failed = StockUiState().finishHistory(Result.failure(IOException()))
        assertNull(failed.history)
        assertEquals("暂时无法更新走势。", failed.historyError)
        assertFalse(failed.historyLoading)

        val chart = PriceHistory("NVDA.US", "1d", listOf(PricePoint("2026-11-25T15:00:00Z", 155.0)))
        val loaded = failed.finishHistory(Result.success(chart))
        assertEquals(chart, loaded.history)
        assertNull(loaded.historyError)
        val offline = loaded.finishHistory(Result.failure(IOException()))
        assertEquals(chart, offline.history)
        val time = formatLocalDateTime(chart.points.single().t)
        assertEquals("暂时无法更新走势。上次走势截至 $time", offline.historyError)

        val retained = loaded.finishHistory(Result.success(chart.copy(points = emptyList())))
        assertEquals(chart, retained.history)
        assertEquals("本次暂无分时数据。上次走势截至 $time", retained.historyError)
        val fresh = chart.copy(points = listOf(PricePoint("2026-11-25T15:01:00Z", 156.0)))
        val retried = retained.finishHistory(Result.success(fresh))
        assertEquals(fresh, retried.history)
        assertNull(retried.historyError)

        val empty = failed.finishHistory(Result.success(chart.copy(points = emptyList())))
        assertNull(empty.history)
        assertNull(empty.historyError)
    }
}
