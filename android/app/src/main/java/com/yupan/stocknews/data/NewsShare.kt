package com.yupan.stocknews.data

import java.net.URLDecoder
import kotlin.math.roundToInt
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

private val encodedBytes = Regex("(?:%[0-9a-fA-F]{2})+")
private val webAddress = Regex("""(?i)https?://[^\s，。！？；]+""")
private val credential = Regex("""(?i)\b(?:bearer\s+|[\w-]*(?:token|api[_-]?key|password|signature)\s*[:=]\s*)[^\s&，。！？；]+""")
private val sentenceEnd = Regex("""[。！？!?\r\n]|\.(?=\s|$)""")

private fun decodedText(text: String): String {
    var value = text
    while (encodedBytes.containsMatchIn(value)) {
        value = encodedBytes.replace(value) { URLDecoder.decode(it.value, "UTF-8") }
    }
    return value
}

internal fun newsShareText(item: NewsItem, serverAddresses: List<String>, tokens: List<String>): String {
    val hosts = serverAddresses.mapNotNull { it.trim().toHttpUrlOrNull()?.host?.trimEnd('.') }.distinct()
    val secrets = tokens.flatMap { listOf(it, decodedText(it)) }.filter(String::isNotBlank).distinct()
    fun redact(text: String): String {
        var clean = webAddress.replace(text, "…")
        clean = credential.replace(clean, "…")
        for (host in hosts) clean = clean.replace(host, "…", ignoreCase = true)
        for (token in secrets) clean = clean.replace(token, "…")
        return clean
    }
    fun cleanText(text: String): String {
        val decoded = decodedText(text)
        val clean = redact(decoded)
        return (if (clean == decoded) redact(text) else clean).trim()
    }

    val link = item.sourceUrl?.trim()?.takeIf { raw ->
        val url = raw.toHttpUrlOrNull() ?: return@takeIf false
        // Inspect the original as well. URL parsing can remove dot segments that contained private text.
        val variants = listOf(raw, decodedText(raw), decodedText(url.toString()))
        url.username.isEmpty() && url.password.isEmpty() && url.channel() == ServerChannel.TUNNEL &&
            variants.none { text ->
                hosts.any { text.contains(it, ignoreCase = true) } ||
                    secrets.any { it in text } || credential.containsMatchIn(text)
            }
    }
    val reason = cleanText(item.reason)
    val firstSentence = sentenceEnd.find(reason)?.let { reason.take(it.range.last + 1).trim() } ?: reason
    return listOfNotNull(cleanText(item.title), "${item.signal.label} · 影响 ${item.impactScore.roundToInt()}", firstSentence, link)
        .filter(String::isNotBlank).joinToString("\n")
}
