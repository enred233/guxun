package com.yupan.stocknews.ui.news

internal fun mediaSourceName(sourceName: String, sourceType: String? = null): String {
    if (sourceType == "custom_rss") return "自定义订阅 · $sourceName"
    if (sourceType == "legacy_rss") return "历史订阅（来源待核实）· $sourceName"
    val name = sourceName.trim()
    return when {
        name.equals("Yahoo Finance", ignoreCase = true) ||
            name.startsWith("Yahoo Finance ", ignoreCase = true) -> "雅虎财经"
        name.equals("CNBC", ignoreCase = true) ||
            name.startsWith("CNBC ", ignoreCase = true) -> "CNBC"
        name.startsWith("财联社") -> "财联社"
        name.startsWith("东方财富") -> "东方财富"
        else -> sourceName
    }
}
