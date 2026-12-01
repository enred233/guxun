package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.NewsItem
import java.text.Normalizer

private const val SPACE = """[\s\p{Zs}]*"""
private const val DATE_NUMBER = "[0-9０-９]{1,2}"
private const val DATELINE = "财联社$SPACE$DATE_NUMBER${SPACE}月$SPACE$DATE_NUMBER${SPACE}日电"
private const val BRACKET_LABEL = "【$SPACE(?:并购动态|公司公告|快讯|财联社电报|早盘|午盘|收盘|独家|传闻|$DATELINE)$SPACE】"
private const val NEWS_LABEL = "(?:传闻|快讯|独家)$SPACE[:：]"
private val headlinePrefixes = Regex("^(?:$SPACE(?:(?:$DATELINE|$BRACKET_LABEL)$SPACE[,，:：、。]?|$NEWS_LABEL))+")

private val leadingBracket = Regex("^【([^】]+)】")
private const val GELONGHUI = "格隆汇$SPACE$DATE_NUMBER${SPACE}月$SPACE$DATE_NUMBER${SPACE}日$SPACE[｜|]"
private val summaryDateline = Regex(
    "^(?:【$DATELINE】|$DATELINE|(?:新浪财经|东方财富网?)讯|智通财经APP获悉|$GELONGHUI)$SPACE[,，:：、。]?$SPACE",
)

private val clauseComma = Regex("""(?<=\p{L})[,，](?=\p{L})""")

private fun headingKey(text: String) = Normalizer.normalize(text, Normalizer.Form.NFC)
    .filterNot(Char::isWhitespace)
    .replace(clauseComma, "")

private fun cleanSummary(text: String?, title: String, rawTitle: String): String? {
    var body = text?.trim().orEmpty()
    if (body.isEmpty()) return null
    val headings = listOfNotNull(
        title,
        leadingBracket.find(title)?.groupValues?.get(1),
        leadingBracket.find(rawTitle.trimStart())?.groupValues?.get(1),
    ).map(::headingKey)
    while (body.isNotEmpty()) {
        val dateline = summaryDateline.find(body)
        if (dateline != null) {
            body = body.substring(dateline.value.length).trimStart()
            continue
        }
        val bracket = leadingBracket.find(body) ?: break
        val key = headingKey(bracket.groupValues[1])
        if (key.isEmpty() || key !in headings) break
        body = body.substring(bracket.value.length).trimStart().trimStart('，', ',', '：', ':').trimStart()
    }
    return body.ifEmpty { null }
}

internal data class NewsHeadlineText(val title: String, val summary: String?) {
    val cardMaxLines: Int
        get() = if (title.codePointCount(0, title.length) > 80) 3 else Int.MAX_VALUE
}

internal fun headlineText(title: String, summary: String? = null): NewsHeadlineText {
    val clean = headlinePrefixes.replaceFirst(title, "").trimStart().ifBlank { title }
    val supplied = summary?.trim()?.takeIf { it.isNotEmpty() }
    if (clean.startsWith('【') && clean.codePointCount(0, clean.length) > 60) {
        val end = clean.indexOf('】')
        if (end > 1) {
            val heading = clean.substring(1, end).trim()
            if (heading.isNotEmpty()) {
                val body = cleanSummary(supplied, heading, title) ?: cleanSummary(clean.substring(end + 1), heading, title)
                return NewsHeadlineText(heading, body)
            }
        }
    }
    return NewsHeadlineText(clean, cleanSummary(supplied, clean, title))
}

internal val NewsItem.displayTitle: String get() = headlineText(title).title

internal fun repeatsSummary(summary: String?, reason: String): Boolean {
    if (summary.isNullOrBlank() || reason.isBlank()) return false
    fun normalize(text: String) = Normalizer.normalize(text, Normalizer.Form.NFKC).lowercase().filter(Char::isLetterOrDigit)
    val left = normalize(summary)
    val right = normalize(reason)
    if (left.isEmpty() || right.isEmpty()) return false
    if (left == right) return true
    if (minOf(left.length, right.length) < 6) return false
    if (left in right || right in left) return true
    val a = left.windowed(2).toSet()
    val b = right.windowed(2).toSet()
    return 2.0 * a.count(b::contains) / (a.size + b.size) >= 0.82
}

internal val NewsItem.originalTitleForDisclosure: String?
    get() {
        val original = titleOriginal?.takeIf { it.isNotBlank() } ?: title
        return original.takeIf { it.trim() != displayTitle.trim() }
    }
