package com.yupan.stocknews.ui.news

import android.content.res.Configuration
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.data.NewsInstrumentRef
import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.PriceHistory
import com.yupan.stocknews.data.PricePoint
import com.yupan.stocknews.data.Quote
import com.yupan.stocknews.data.ScoreBreakdown
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import com.yupan.stocknews.ui.theme.StockNewsTheme
import java.time.Instant

private val previewNow = Instant.now()
private val previewStock = NewsInstrumentRef("NVDA.US", nameZh = "英伟达", market = Market.US, changePct = 2.14)
private val previewNews = NewsItem(
    id = "preview-news",
    title = "英伟达上调本季营收预期，数据中心业务带动增长",
    sourceName = "公司公告",
    publishedAt = previewNow.minusSeconds(12 * 60).toString(),
    isRumor = false,
    verificationStatus = VerificationStatus.OFFICIAL,
    impactScore = 86.0,
    signal = Signal.POSITIVE,
    reason = "更多云服务商扩大算力投入，拉动了数据中心芯片需求。",
    instruments = listOf(previewStock),
    sourceUrl = "https://nvidianews.nvidia.com/",
    author = "英伟达",
    titleOriginal = "NVIDIA raises quarterly revenue outlook",
    analysis = "新指引高于此前市场预期。接下来可留意订单交付和利润率，单季上调也可能包含交付时间变化。",
    scoreBreakdown = ScoreBreakdown(0.89, 0.82, 0.98, 0.66, 0.92),
)
private val previewRumor = NewsItem(
    id = "preview-rumor",
    title = "公开论坛讨论某游戏项目可能推迟测试",
    sourceName = "公开论坛",
    publishedAt = previewNow.minusSeconds(36 * 60).toString(),
    isRumor = true,
    verificationStatus = VerificationStatus.UNVERIFIED,
    impactScore = 49.0,
    signal = Signal.NEUTRAL,
    reason = "讨论尚无公开排期或独立来源支持，影响暂时难以判断。",
    instruments = listOf(NewsInstrumentRef("00700.HK", nameZh = "腾讯控股", market = Market.HK, changePct = -0.46)),
    author = "社区用户",
    credibility = 35,
    scoreBreakdown = ScoreBreakdown(0.29, 0.55, 0.35, null, 0.79),
)

@Preview(name = "热点卡片 / 浅色", group = "热点", locale = "zh-rCN", widthDp = 393)
@Preview(name = "热点卡片 / 深色", group = "热点", locale = "zh-rCN", widthDp = 393, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun NewsCardPreview() {
    StockNewsTheme(dynamicColor = false) {
        Surface {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                HotNewsCard(previewNews, onClick = {})
                HotNewsCard(previewRumor, onClick = {})
            }
        }
    }
}

@Preview(name = "热点 / 浅色", group = "热点", locale = "zh-rCN", widthDp = 393, heightDp = 800)
@Preview(name = "热点 / 深色", group = "热点", locale = "zh-rCN", widthDp = 393, heightDp = 800, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun HotScreenPreview() {
    StockNewsTheme(dynamicColor = false) {
        HotScreen(
            state = HotUiState(
                items = listOf(previewNews, previewRumor),
                updatedAt = previewNow,
                source = HotSource.Demo,
            ),
            onFiltersChange = {},
            onRefresh = {},
            onOpenNews = {},
            onLoadMore = {},
        )
    }
}

@Preview(name = "新闻详情 / 浅色", group = "新闻详情", locale = "zh-rCN", widthDp = 393, heightDp = 1000)
@Preview(name = "新闻详情 / 深色", group = "新闻详情", locale = "zh-rCN", widthDp = 393, heightDp = 1000, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun NewsDetailPreview() {
    val id = previewStock.instrumentId
    val quote = Quote(id, Currency.USD, previewNow.toString(), 15, last = 186.40, changePct = 2.14)
    val prices = listOf(182.2, 182.5, 182.9, 182.7, 183.6, 183.9, 183.5, 184.7, 185.4, 185.9, 185.5, 186.4)
    val history = PriceHistory(
        instrumentId = id,
        range = "1d",
        points = prices.mapIndexed { index, value -> PricePoint(previewNow.minusSeconds((prices.lastIndex - index) * 300L).toString(), value) },
        prevClose = 182.49,
        currency = Currency.USD,
    )
    StockNewsTheme(dynamicColor = false) {
        NewsDetailScreen(
            state = NewsDetailUiState(
                item = previewNews,
                quotes = mapOf(id to quote),
                histories = mapOf(id to history),
                loading = false,
            ),
            onBack = {},
            onRefresh = {},
            onOpenInstrument = {},
            shareText = { it.title },
        )
    }
}
