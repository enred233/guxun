package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.data.DataSource
import com.yupan.stocknews.data.NewsFeed
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import java.time.Instant
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class HotRefreshTest {
    private val now = Instant.parse("2026-11-25T08:00:00Z")
    private fun item(id: String) = NewsItem(
        id, id, "来源", now.toString(), false, VerificationStatus.NEWS, 80.0, Signal.POSITIVE, "理由", emptyList(),
    )
    private val visible = listOf(item("first"), item("second"), item("page2"))
    private val reading = HotUiState(items = visible, updatedAt = now.minusSeconds(60), source = HotSource.Live,
        nextCursor = "page3", hasLoadedMore = true)
    private fun page(vararg ids: String) = NewsFeed(ids.map(::item), now, DataSource.LIVE, nextCursor = "new-page2")

    @Test fun silentPollsKeepReadingPositionCursorAndDistinctPendingStories() {
        val staged = reading.stagePage(page("new1", "first")).stagePage(page("new2", "first", "new2"))
        assertEquals(visible, staged.items)
        assertEquals(reading.nextCursor, staged.nextCursor)
        assertEquals(reading.updatedAt, staged.updatedAt)
        assertEquals(2, staged.pendingCount)
        val accepted = staged.acceptPending()
        assertEquals(listOf("new2", "first", "new1", "second", "page2"), accepted.items.map { it.id })
        assertEquals("page3", accepted.nextCursor)
        assertEquals(now, accepted.updatedAt)
        assertEquals(0, accepted.pendingCount)
    }

    @Test fun onlyAnUnpagedListAdoptsTheNewHeadCursor() {
        val head = page("new", "first")
        val firstPage = reading.copy(hasLoadedMore = false, nextCursor = null)
        assertEquals(head.nextCursor, firstPage.stagePage(head).acceptPending().nextCursor)
        assertNull(reading.copy(nextCursor = null).stagePage(head).acceptPending().nextCursor)
    }

    @Test fun disjointHeadStopsAtTheFirstKnownIdAndRestoresTheOldTailCursor() {
        for (tailCursor in listOf(null, "older")) {
            val old = reading.copy(items = listOf("D", "C", "B", "A").map(::item), nextCursor = tailCursor)
            val head = old.stagePage(page("G", "F")).acceptPending()
            val cursor = requireNotNull(head.nextCursor)
            val joined = head.appendPage(page("E", "D"), cursor, setOf(cursor))
            assertEquals(listOf("G", "F", "E", "D", "C", "B", "A"), joined.items.map { it.id })
            assertEquals(tailCursor, joined.nextCursor)
            assertNull(joined.tailToRejoin)
        }
    }

    @Test fun acceptingNewHeadWhileReadingPageThreeRequestsPageFourNext() = runBlocking {
        withTimeout(5_000) {
            val requests = mutableListOf<String?>()
            val query = HotQuery(AppSettings(), HotFilters(), emptyList())
            val state = MutableStateFlow(HotUiState())
            val feed = HotFeed(this, state) { _, cursor ->
                requests += cursor
                when (cursor) {
                    null -> if (requests.size == 1) {
                        page("a").copy(nextCursor = "20")
                    } else {
                        page("new", "a").copy(nextCursor = "20")
                    }
                    "20" -> page("b").copy(nextCursor = "40")
                    "40" -> page("c").copy(nextCursor = "60")
                    "60" -> page("d").copy(nextCursor = null)
                    else -> error("Unexpected cursor")
                }
            }
            val job = launch { feed.collect(flowOf(query)) }
            try {
                state.first { it.nextCursor == "20" }
                feed.loadMoreHot()
                state.first { it.nextCursor == "40" }
                feed.loadMoreHot()
                state.first { it.nextCursor == "60" }
                feed.poll()
                state.first { it.pendingCount == 1 }
                feed.acceptPendingHot()
                assertEquals("60", state.value.nextCursor)
                feed.loadMoreHot()
                val end = state.first { it.nextCursor == null }
                assertEquals(listOf(null, "20", "40", null, "60"), requests)
                assertEquals(listOf("new", "a", "b", "c", "d"), end.items.map { it.id })
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun aCacheFallbackKeepsTheVisibleSnapshotAndTimestamp() {
        val staged = reading.stagePage(page("new", "first"))
        val offline = staged.stagePage(page("new").copy(source = DataSource.CACHE))
        assertEquals(HotSource.Cache, offline.source)
        assertEquals(visible, offline.items)
        assertEquals(reading.updatedAt, offline.updatedAt)
        assertEquals(1, offline.pendingCount)
    }

    @Test fun disjointHeadsBridgeMultiplePagesAndRetryBeforeRejoiningAnExhaustedTail() = runBlocking {
        withTimeout(5_000) {
            val requests = mutableListOf<String?>()
            val state = MutableStateFlow(HotUiState())
            var firstPages = 0
            var retry = false
            val feed = HotFeed(this, state) { _, cursor ->
                requests += cursor
                when (cursor) {
                    null -> when (++firstPages) {
                        1 -> page("D", "C").copy(nextCursor = "old")
                        2 -> page("G", "F")
                        else -> page("I", "H").copy(nextCursor = "gap1")
                    }
                    "old" -> page("B", "A").copy(nextCursor = null)
                    "gap1" -> page("G", "F").copy(nextCursor = "gap2")
                    "gap2" -> {
                        if (!retry) error("temporary failure")
                        page("E", "D").copy(nextCursor = "after-overlap")
                    }
                    else -> error("Unexpected cursor")
                }
            }
            val job = launch { feed.collect(flowOf(HotQuery(AppSettings(), HotFilters(), emptyList()))) }
            try {
                state.first { it.nextCursor == "old" }
                feed.loadMoreHot()
                state.first { it.hasLoadedMore && it.nextCursor == null }
                feed.poll()
                state.first { it.pendingCount == 2 }
                feed.poll()
                state.first { it.pendingCount == 4 }
                feed.acceptPendingHot()
                val failed = state.first { it.error != null }
                assertEquals("gap2", failed.nextCursor)
                retry = true
                feed.loadMoreHot()
                val joined = state.first { it.tailToRejoin == null }
                assertEquals(listOf("I", "H", "G", "F", "E", "D", "C", "B", "A"), joined.items.map { it.id })
                assertNull(joined.nextCursor)
                assertEquals(listOf(null, "old", null, null, "gap1", "gap2", "gap2"), requests)
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun aDenialUpdatesItsVisibleCardWhileNewHeadlinesWait() {
        val rumor = item("first").copy(isRumor = true)
        val denial = rumor.copy(rumorStatus = "denied")
        val state = reading.copy(items = listOf(rumor) + visible.drop(1))
            .stagePage(NewsFeed(listOf(item("new"), denial), now, DataSource.LIVE))
        assertEquals(listOf(denial) + visible.drop(1), state.items)
        assertEquals(1, state.pendingCount)
        assertEquals(reading.nextCursor, state.nextCursor)
    }

    @Test fun aWithdrawnConfirmationUpdatesBeforeAcceptingNewHeadlines() {
        val confirmed = item("first").copy(isRumor = true, rumorStatus = "confirmed")
        for (status in listOf("unverified", null)) {
            val withdrawn = confirmed.copy(rumorStatus = status)
            val staged = reading.copy(items = listOf(confirmed) + visible.drop(1))
                .stagePage(NewsFeed(listOf(item("new"), withdrawn), now, DataSource.LIVE))
            assertEquals(withdrawn, staged.items.first())
            assertNull(staged.items.first().resolution)
            assertEquals(true, staged.items.first().unverified)
            assertEquals(1, staged.pendingCount)
            assertEquals(withdrawn, staged.acceptPending().items.single { it.id == confirmed.id })
        }
    }

    @Test fun aRejoinedPageUsesTheCurrentVerdictAtTheOverlap() {
        val confirmed = item("old").copy(isRumor = true, rumorStatus = "confirmed")
        val withdrawn = confirmed.copy(rumorStatus = "unverified")
        val head = reading.copy(items = listOf(confirmed)).stagePage(page("new")).acceptPending()
        val joined = head.appendPage(NewsFeed(listOf(withdrawn), now, DataSource.LIVE), "new-page2", emptySet())
        assertEquals(listOf(item("new"), withdrawn), joined.items)
    }

    @Test fun unchangedIdsRefreshInPlaceAndAFirstEmptyResultCanReceiveNews() {
        val revised = item("second").copy(title = "更新后的标题")
        val updated = reading.stagePage(NewsFeed(listOf(revised, item("first")), now, DataSource.LIVE))
        assertNull(updated.pendingPage)
        assertEquals(listOf(visible.first(), revised, visible.last()), updated.items)
        assertEquals(now, updated.updatedAt)
        assertEquals(1, reading.copy(items = emptyList()).stagePage(page("new")).pendingCount)
    }

    @Test fun liveDetailCorrectsAnOlderPageAndRequestsAFreshHead() = runBlocking {
        withTimeout(5_000) {
            val query = HotQuery(AppSettings(), HotFilters(), emptyList())
            val state = MutableStateFlow(HotUiState())
            val confirmed = item("older").copy(isRumor = true, rumorStatus = "confirmed")
            val withdrawn = confirmed.copy(rumorStatus = "unverified")
            var heads = 0
            val feed = HotFeed(this, state) { _, cursor ->
                if (cursor != null) NewsFeed(listOf(confirmed), now, DataSource.LIVE)
                else if (++heads == 1) page("first") else page("new", "first")
            }
            val job = launch { feed.collect(flowOf(query)) }
            try {
                state.first { it.nextCursor != null }
                feed.loadMoreHot()
                state.first { confirmed in it.items }
                feed.onLiveDetail(query.settings, withdrawn, detailVerdictChanged = false)
                assertEquals(withdrawn, state.value.items.last())
                state.first { it.pendingCount == 1 }
                feed.acceptPendingHot()
                assertEquals(listOf(item("new"), item("first"), withdrawn), state.value.items)
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun resumePollRevisesInPlaceAndPullToRefreshReplacesTheHead() = runBlocking {
        withTimeout(5_000) {
            val state = MutableStateFlow(HotUiState())
            val confirmed = item("first").copy(isRumor = true, rumorStatus = "confirmed")
            val withdrawn = confirmed.copy(rumorStatus = "unverified")
            var response = NewsFeed(listOf(confirmed), now, DataSource.LIVE)
            val feed = HotFeed(this, state) { _, _ -> response }
            val job = launch { feed.collect(flowOf(HotQuery(AppSettings(), HotFilters(), emptyList()))) }
            try {
                state.first { it.items == listOf(confirmed) }
                response = response.copy(items = listOf(item("new"), withdrawn))
                feed.poll()
                val resumed = state.first { it.pendingCount == 1 }
                assertEquals(listOf(withdrawn), resumed.items)
                feed.refresh()
                val pulled = state.first { it.manualUpdateAt != null }
                assertEquals(response.items, pulled.items)
                assertEquals(0, pulled.pendingCount)
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun filteredOutRevisionsDisappearFromVisibleAndStagedHeadlines() {
        val old = reading.stagePage(page("will-be-excluded", "first"))
        val incoming = page("new", "second").copy(excludedIds = setOf("first", "will-be-excluded"))
        val accepted = old.stagePage(incoming).acceptPending()
        assertEquals(listOf("new", "second", "page2"), accepted.items.map { it.id })
    }

    @Test fun anInFlightOlderPageCannotRestoreAWithdrawnVerdict() = runBlocking {
        withTimeout(5_000) {
            val state = MutableStateFlow(HotUiState())
            val query = HotQuery(AppSettings(), HotFilters(), emptyList())
            val confirmed = item("story").copy(isRumor = true, rumorStatus = "confirmed")
            val withdrawn = confirmed.copy(rumorStatus = "unverified")
            val pageStarted = CompletableDeferred<Unit>()
            val releaseOldPage = CompletableDeferred<Unit>()
            var latest = confirmed
            val feed = HotFeed(this, state) { _, cursor ->
                val atRequest = latest
                if (cursor == null) NewsFeed(listOf(atRequest), now, DataSource.LIVE, "page2")
                else {
                    if (pageStarted.complete(Unit)) releaseOldPage.await()
                    NewsFeed(listOf(atRequest, item("older")), now, DataSource.LIVE)
                }
            }
            val job = launch { feed.collect(flowOf(query)) }
            try {
                state.first { it.nextCursor != null }
                feed.loadMoreHot()
                pageStarted.await()
                latest = withdrawn
                feed.onLiveDetail(query.settings, withdrawn, detailVerdictChanged = true)
                releaseOldPage.complete(Unit)
                val loaded = state.first { it.hasLoadedMore }
                assertEquals(listOf(withdrawn, item("older")), loaded.items)
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun aLateContinuationCannotUndoAHeadPollWhileRejoiningTheTail() =
        checkLateContinuation(includeRumors = true)

    @Test fun aLateContinuationCannotRestoreACardExcludedByANewerHeadPoll() =
        checkLateContinuation(includeRumors = false)

    private fun checkLateContinuation(includeRumors: Boolean) = runBlocking {
        withTimeout(5_000) {
            val state = MutableStateFlow(HotUiState())
            val query = HotQuery(AppSettings(), HotFilters(includeRumors = includeRumors), emptyList())
            val confirmed = item("story").copy(isRumor = true, rumorStatus = "confirmed", rumorStatusAt = now.toString())
            val withdrawn = confirmed.copy(rumorStatus = "unverified", rumorStatusAt = now.minusSeconds(3600).toString())
            val updatedTail = listOf(withdrawn).filter { includeRumors }
            val pageStarted = CompletableDeferred<Unit>()
            val releaseOldPage = CompletableDeferred<Unit>()
            var heads = 0
            val feed = HotFeed(this, state) { _, cursor ->
                if (cursor == null) when (++heads) {
                    1 -> NewsFeed(listOf(confirmed), now, DataSource.LIVE)
                    2 -> page("new")
                    else -> NewsFeed(updatedTail, now, DataSource.LIVE,
                        excludedIds = if (includeRumors) emptySet() else setOf(confirmed.id))
                } else {
                    assertEquals("new-page2", cursor)
                    pageStarted.complete(Unit)
                    releaseOldPage.await()
                    NewsFeed(listOf(item("bridge"), confirmed), now, DataSource.LIVE)
                }
            }
            val job = launch { feed.collect(flowOf(query)) }
            try {
                state.first { it.items == listOf(confirmed) }
                feed.poll()
                state.first { it.pendingCount == 1 }
                feed.acceptPendingHot()
                pageStarted.await()
                feed.poll()
                state.first { it.tailToRejoin?.items == updatedTail }
                releaseOldPage.complete(Unit)
                val joined = state.first { it.tailToRejoin == null }
                assertEquals(listOf(item("new"), item("bridge")) + updatedTail, joined.items)
            } finally {
                job.cancelAndJoin()
            }
        }
    }

    @Test fun cachedRetryCannotReinsertTheOnlyOfficialFollowupAfterItLeavesTheFilter() = runBlocking {
        withTimeout(5_000) {
            val query = HotQuery(AppSettings(), HotFilters(onlyRumors = true), emptyList())
            val state = MutableStateFlow(HotUiState())
            val official = item("official").copy(rumorStatus = "confirmed")
            val snapshot = NewsFeed(listOf(official), now, DataSource.LIVE)
            var response = snapshot
            val requested = Channel<Unit>(Channel.UNLIMITED)
            val feed = HotFeed(this, state) { _, _ ->
                requested.trySend(Unit)
                response
            }
            val job = launch { feed.collect(flowOf(query)) }
            try {
                requested.receive()
                state.first { it.items == listOf(official) }
                response = snapshot.copy(source = DataSource.CACHE)
                feed.onLiveDetail(query.settings, official.copy(rumorStatus = null), detailVerdictChanged = true)
                requested.receive()
                state.first { it.source == HotSource.Cache && it.items.isEmpty() }
                feed.refresh()
                requested.receive()
                assertEquals(emptyList<NewsItem>(), state.value.items)
            } finally {
                job.cancelAndJoin()
            }
        }
    }
}
