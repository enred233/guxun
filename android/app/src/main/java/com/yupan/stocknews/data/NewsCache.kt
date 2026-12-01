package com.yupan.stocknews.data

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.security.MessageDigest
import java.time.Instant
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException

@Serializable
internal data class CachedNewsPage(
    val response: NewsListResponse,
    val updatedAt: String,
    val requestedAt: String = updatedAt,
)

@Serializable
private data class CachedRumorVerdict(
    val requestedAt: String,
    val isRumor: Boolean,
    val verificationStatus: VerificationStatus,
    val rumorStatus: String?,
    val rumorStatusAt: String?,
) {
    constructor(item: NewsItem, requestedAt: String) : this(
        requestedAt, item.isRumor, item.verificationStatus, item.rumorStatus, item.rumorStatusAt,
    )

    val requestTime get() = instantOrNull(requestedAt) ?: Instant.EPOCH

    fun applyTo(item: NewsItem) = item.copy(
        isRumor = isRumor, verificationStatus = verificationStatus, rumorStatus = rumorStatus, rumorStatusAt = rumorStatusAt,
    )
}

internal class NewsCache(private val directory: File) {
    suspend fun readPage(servingAddress: String, pageKey: String): CachedNewsPage? = onDisk {
        val page = read<CachedNewsPage>(file(servingAddress, "page", pageKey)) ?: return@onDisk null
        val verdicts = read<Map<String, CachedRumorVerdict>>(file(servingAddress, "verdicts")).orEmpty()
        if (verdicts.isEmpty()) return@onDisk page
        val requestedAt = instantOrNull(page.requestedAt) ?: Instant.EPOCH
        val items = page.response.items.map { item ->
            verdicts[item.id]?.takeIf { it.requestTime >= requestedAt }?.applyTo(item) ?: item
        }
        page.copy(response = page.response.copy(items = items))
    }

    suspend fun savePage(servingAddress: String, pageKey: String?, page: CachedNewsPage) = onDisk {
        val verdictFile = file(servingAddress, "verdicts")
        val known = read<Map<String, CachedRumorVerdict>>(verdictFile).orEmpty()
        if (known.isNotEmpty()) {
            val requestedAt = instantOrNull(page.requestedAt) ?: Instant.EPOCH
            // Later list reads can revise a verdict first tracked through a detail read.
            val revisions = page.response.items.mapNotNull { item ->
                known[item.id]?.takeIf { it.requestTime < requestedAt }
                    ?.let { item.id to CachedRumorVerdict(item, page.requestedAt) }
            }
            if (revisions.isNotEmpty()) write(verdictFile, known + revisions)
        }
        if (pageKey != null) write(file(servingAddress, "page", pageKey), page)
        val archiveFile = file(servingAddress, "archive")
        val older = read<List<NewsItem>>(archiveFile).orEmpty()
        val archive = (page.response.items + older).distinctBy(NewsItem::id).take(200)
        write(archiveFile, archive)
    }

    suspend fun readArticle(servingAddress: String, id: String): NewsItem? = onDisk {
        val item = read<List<NewsItem>>(file(servingAddress, "articles"))?.find { it.id == id }
            ?: read<List<NewsItem>>(file(servingAddress, "archive"))?.find { it.id == id }
            ?: return@onDisk null
        read<Map<String, CachedRumorVerdict>>(file(servingAddress, "verdicts"))?.get(id)?.applyTo(item) ?: item
    }

    suspend fun saveArticle(servingAddress: String, article: NewsItem, requestedAt: Instant? = null) = onDisk {
        // Notification snapshots can supply an offline article, while live detail reads track its verdict.
        if (requestedAt != null) {
            val verdictFile = file(servingAddress, "verdicts")
            val known = read<Map<String, CachedRumorVerdict>>(verdictFile).orEmpty()
            val previous = known[article.id]
            if (previous == null || previous.requestTime <= requestedAt) {
                write(verdictFile, known + (article.id to CachedRumorVerdict(article, requestedAt.toString())))
            }
        }
        val file = file(servingAddress, "articles")
        val older = read<List<NewsItem>>(file).orEmpty()
        write(file, (listOf(article) + older).distinctBy(NewsItem::id).take(100))
    }

    suspend fun readInstrumentName(servingAddress: String, id: String): String? = onDisk {
        read<Map<String, String>>(file(servingAddress, "instrument-names"))?.get(id)
    }

    suspend fun saveInstrumentName(servingAddress: String, id: String, name: String) = onDisk {
        val file = file(servingAddress, "instrument-names")
        val older = read<Map<String, String>>(file).orEmpty()
        val names = linkedMapOf(id to name)
        older.entries.asSequence().filter { it.key != id }.take(199).forEach { (key, value) ->
            names[key] = value
        }
        write(file, names)
    }

    private suspend fun <T> onDisk(block: () -> T): T =
        withContext(Dispatchers.IO) { mutex.withLock { block() } }

    private fun file(vararg key: String): File {
        val hash = MessageDigest.getInstance("SHA-256").digest(key.joinToString("\u0000").toByteArray())
        val name = hash.joinToString("") { "%02x".format(it.toInt() and 0xff) }
        return File(directory, name)
    }

    private fun replace(from: File, to: File) {
        Files.move(from.toPath(), to.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
    }

    private fun restoreBackup(file: File) {
        // Older Android versions of AtomicFile left the previous complete entry as .bak.
        val backup = File(file.path + ".bak")
        if (backup.exists()) replace(backup, file)
    }

    private inline fun <reified T> read(file: File): T? = try {
        restoreBackup(file)
        wireJson.decodeFromString<T>(file.readText())
    } catch (_: IOException) {
        null
    } catch (_: SerializationException) {
        null
    }

    private inline fun <reified T> write(file: File, value: T) {
        val bytes = wireJson.encodeToString(value).toByteArray()
        val pending = File(file.path + ".new")
        try {
            Files.createDirectories(directory.toPath())
            restoreBackup(file)
            pending.outputStream().use { stream ->
                stream.write(bytes)
                stream.fd.sync()
            }
            replace(pending, file)
        } catch (_: IOException) {
            pending.delete()
        }
    }

    private companion object {
        val mutex = Mutex()
    }
}
