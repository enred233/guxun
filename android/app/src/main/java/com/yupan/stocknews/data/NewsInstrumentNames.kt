package com.yupan.stocknews.data

internal val NewsInstrumentRef.symbol: String
    get() = instrumentId.substringBeforeLast('.')

internal val NewsInstrumentRef.reportedName: String?
    get() = nameZh.usableInstrumentName(instrumentId, symbol)

internal fun NewsInstrumentRef.newsDisplayName(resolvedName: String?): String =
    reportedName ?: resolvedName ?: symbol

internal fun Instrument.newsDisplayName(): String? {
    val chineseName = nameZh.usableInstrumentName(id, symbol)
    if (chineseName != null) return chineseName
    val englishName = nameEn?.trim()?.replace(shareTypeSuffix, "").usableInstrumentName(id, symbol) ?: return null
    return englishName.replace(companySuffix, "").trimEnd(',', '-', ' ')
        .usableInstrumentName(id, symbol) ?: englishName
}

private fun String?.usableInstrumentName(id: String, symbol: String): String? = this?.trim()?.takeIf {
    it.isNotEmpty() && !it.equals(id, ignoreCase = true) && !it.equals(symbol, ignoreCase = true)
}

private val shareTypeSuffix = Regex(
    """[\s,-]+(?:(?:Class [A-Z] )?(?:Common (?:Stock|Shares)|Ordinary Shares)|American Depositary (?:Shares|Receipts)|ADS|ADR)""" +
        """(?:\s*\([^()]*\)|[\s,]+(?:each\s+)?representing\b.*)?$""",
    RegexOption.IGNORE_CASE,
)

private val companySuffix = Regex(
    """[\s,]+(?:Co\.? Ltd|Company Limited|Inc(?:orporated)?|Corp(?:oration)?|Ltd|Limited|PLC|Company|Co)\.?$""",
    RegexOption.IGNORE_CASE,
)
