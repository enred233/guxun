package com.yupan.stocknews.data

import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class NewsBookmarksTest {
    @get:Rule val folder = TemporaryFolder()

    private val article = NewsItem(
        "a", "标题", "媒体", "2026-11-24T12:00:00Z", false, VerificationStatus.NEWS,
        83.0, Signal.POSITIVE, "理由", listOf(NewsInstrumentRef("AAPL.US")), summary = "摘要",
    )

    private suspend fun withStore(block: suspend (NewsBookmarks) -> Unit) {
        withPreferenceStore(File(folder.root, "bookmarks.preferences_pb")) { preferences ->
            block(NewsBookmarks(preferences))
        }
    }

    @Test
    fun snapshotsSurviveReopeningAndMutationsAreIdempotent() = runBlocking {
        val other = article.copy(id = "b")
        withStore { store ->
            store.setSaved(article, true)
            store.setSaved(other, true)
            store.setSaved(article, true)
        }
        withStore { reopened ->
            assertEquals(listOf(other, article), reopened.entries.first().map { it.item })
            reopened.setSaved(article, false)
            reopened.setSaved(article, false)
            assertEquals(listOf(other), reopened.entries.first().map { it.item })
        }
    }

    @Test
    fun concurrentWritesPreserveBothArticlesAndCapacityEvictsOldest() = runBlocking {
        withStore { store ->
            val first = launch { store.setSaved(article, true) }
            val second = launch { store.setSaved(article.copy(id = "b"), true) }
            first.join()
            second.join()
            assertEquals(setOf("a", "b"), store.entries.first().map { it.item.id }.toSet())
            for (id in 1..201) store.setSaved(article.copy(id = id.toString()), true)
            assertEquals((201 downTo 2).map(Int::toString), store.entries.first().map { it.item.id })
        }
    }
}
