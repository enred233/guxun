package com.yupan.stocknews.data

import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class WatchlistTransferTest {
    @get:Rule val folder = TemporaryFolder()
    private val stock = Instrument("BRK.B.US", Market.US, "NYSE", "BRK.B", Currency.USD, true, "伯克希尔", "Berkshire")
    private val item = """{"id":"BRK.B.US","symbol":"BRK.B","market":"US"}"""

    @Test fun versionOneRoundTripsOnlyIdentityAndNames() {
        val json = exportWatchlist(listOf(stock))
        val parsed = parseWatchlistImport(json, emptySet())
        assertEquals(listOf(BackupItem(stock.id, stock.symbol, stock.market, stock.nameZh, stock.nameEn)), parsed.newItems)
        assertFalse(json.contains("tradable_for_mainland"))
        assertEquals("""{"version":1,"items":[]}""", exportWatchlist(emptyList()))
        assertEquals(WatchlistImport(emptyList(), 0, 0), parseWatchlistImport(exportWatchlist(emptyList()), emptySet()))
    }

    @Test fun rejectsMalformedDocumentsAndUnsupportedVersions() {
        for (bad in listOf("{", "[]", "{}", """{"version":2,"items":[]}""", """{"version":"1","items":[]}""",
            """{"version":1,"items":{}}""", """{"version":1}""")) {
            assertThrows(DataUnavailableException::class.java) { parseWatchlistImport(bad, emptySet()) }
        }
    }

    @Test fun rejectsInvalidRowsAndPreservesValidSiblings() {
        val rows = listOf(item, "null", "7", "{}", item.replace("BRK.B.US", "BRK.B.HK"),
            item.replace("\"US\"", "\"ZZ\""), item.replace("\"BRK.B\"", "\"\""),
            item.replace("\"symbol\":\"BRK.B\",", ""))
        val parsed = parseWatchlistImport("""{"version":1,"items":[${rows.joinToString(",")}]}""", emptySet())
        assertEquals(listOf(stock.id), parsed.newItems.map { it.id })
        assertEquals(rows.size - 1, parsed.invalid)
    }

    @Test fun skipsExistingAndRepeatedIdsAndKeepsLeadingZeroes() {
        val hk = """{"id":"00700.HK","symbol":"00700","market":"HK"}"""
        val a = """{"id":"000001.SZ","symbol":"000001","market":"A"}"""
        val parsed = parseWatchlistImport("""{"version":1,"items":[$item,$hk,$hk,$a]}""", setOf(stock.id))
        assertEquals(listOf("00700.HK", "000001.SZ"), parsed.newItems.map { it.id })
        assertEquals(2, parsed.skipped)
        assertEquals(0, parsed.invalid)
    }

    @Test fun mergeIsAtomicAndQueuedOnceAndRefusesAModeChange() = runBlocking {
        withPreferenceStore(File(folder.root, "watch.preferences_pb")) { prefs ->
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            val live = store.settings.first()
            assertEquals(1, store.addWatchlistItems(listOf(stock, stock), expected = live))
            assertEquals(0, store.addWatchlistItems(listOf(stock), expected = live))
            assertEquals(listOf(stock.id), store.pendingChanges().map { it.instrumentId })
            store.setDemoMode(true)
            val failure = runCatching { store.addWatchlistItems(listOf(stock), expected = live) }.exceptionOrNull()
            assertEquals(DataUnavailableException::class.java, failure?.javaClass)
            assertEquals(emptyList<Instrument>(), store.watchlist.first())
            store.setDemoMode(false)
            assertEquals(listOf(stock), store.watchlist.first())
        }
    }

    @Test fun serverConfirmedImportsDoNotQueueAnotherUploadOrUndoANewerRemoval() = runBlocking {
        withPreferenceStore(File(folder.root, "import.preferences_pb")) { prefs ->
            val store = StockStore(prefs, BuiltInServers(emptyList(), "")) { emptyList() }
            val live = store.settings.first()
            store.addWatchlistItems(listOf(stock), expected = live, syncedRevisions = emptySet())
            assertEquals(listOf(stock), store.watchlist.first())
            assertEquals(0, store.pendingChanges().size)
            store.removeWatchlist(stock.id)
            store.addWatchlistItems(listOf(stock), expected = live, syncedRevisions = emptySet())
            assertEquals(emptyList<Instrument>(), store.watchlist.first())
            val removal = store.pendingChanges().single()
            store.addWatchlistItems(listOf(stock), expected = live, syncedRevisions = setOf(removal.revision))
            assertEquals(listOf(stock), store.watchlist.first())
            assertEquals(0, store.pendingChanges().size)
        }
    }
}
