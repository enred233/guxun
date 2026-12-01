package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.MarketMood
import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MarketMoodRefreshTest {
    @Test fun aFailedPollKeepsTheCardTimeAndRecoveryDoesNotMoveTheReader() {
        val first = MarketMood("2026-11-25T04:00:00Z", "中性", 50, "午间", 1, 1, 0,
            emptyList(), emptyList(), emptyList())
        val later = first.copy(asOf = "2026-11-25T04:02:00Z", headline = "午间更新")
        val cache = MarketMoodFeed()
        val feed = cache.forServer("server-a")
        var shown = false
        var index = 1
        val polls = listOf(Result.success(first), Result.failure(IOException()), Result.success(later))
        for ((i, poll) in polls.withIndex()) {
            feed.finishMoodPoll(poll)
            val card = cache.forServer("server-a").value
            assertEquals(if (i < 2) first else later, card)
            if (shouldRevealFirstMood(shown, index, 0, false)) index = 0
            shown = card != null
            assertEquals(1, index)
        }
        assertTrue(shouldRevealFirstMood(false, 0, 0, false))
        assertFalse(shouldRevealFirstMood(true, 0, 0, false))
        assertFalse(shouldRevealFirstMood(false, 0, 1, false))
        assertFalse(shouldRevealFirstMood(false, 0, 0, true))
        val switched = cache.forServer("server-b")
        feed.finishMoodPoll(Result.success(first))
        assertNull(switched.value)
        assertNull(cache.forServer("server-a").value)
    }
}
