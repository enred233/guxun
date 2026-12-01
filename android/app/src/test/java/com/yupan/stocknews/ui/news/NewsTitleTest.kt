package com.yupan.stocknews.ui.news

import com.yupan.stocknews.data.NewsItem
import com.yupan.stocknews.data.Signal
import com.yupan.stocknews.data.VerificationStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NewsTitleTest {
    @Test
    fun summaryKeepsDifferentSignsDecimalsAndUnits() {
        for ((title, heading) in listOf(
            "+15%" to "-15%", "-15%" to "+15%", "−15%" to "15%",
            "1.5%" to "15%", "15%" to "15", "15万元" to "15亿元",
            "1,500" to "1.500",
        )) {
            val summary = "【公司净利润同比$heading】详见公告。"
            assertEquals(summary, headlineText("公司净利润同比$title", summary).summary)
        }
        assertEquals("详见公告。", headlineText("公司净利润同比-1.5%", "【公司净利润同比 -1.5%】详见公告。").summary)
    }

    @Test
    fun summaryDropsOnlyMatchingHeadingsAndLeadingDatelines() {
        val title = "理想汽车三季度财报公布，营收增长"
        val heading = "【理想汽车三季度财报公布 营收增长】"
        val body = "本季度交付量同比增长。"
        listOf("${heading}财联社11月25日电，", "新浪财经讯，$heading", "东方财富网讯：", "智通财经APP获悉，", "格隆汇11月25日｜")
            .forEach { assertEquals(body, headlineText(title, it + body).summary) }
        assertNull(headlineText(title, heading).summary)
        assertEquals("【另一家公司】$body", headlineText(title, "【另一家公司】$body").summary)
        assertEquals("据财联社11月25日电，$body", headlineText(title, "据财联社11月25日电，$body").summary)
        assertEquals(body, headlineText("【快讯】$title", "【快讯】$body").summary)
    }

    @Test
    fun stripsCommonLeadingPrefixes() {
        listOf("财联社11月25日电，", "【财联社1月2日电】", "【并购动态】", "【公司公告】", "【早盘】", "【财联社电报】", "传闻：", "快讯：", "独家：")
            .forEach { prefix ->
                val item = news.copy(title = "$prefix${news.title}")
                assertEquals(item.title, news.title, item.displayTitle)
            }
    }

    @Test
    fun preservesBracketedEventsAndUnknownLabelsAfterKnownPrefixes() {
        for (title in listOf("【腾讯收购某工作室】港股早盘走高", "【公司公告回购】股价上涨", "【未收录栏目】正文")) {
            assertEquals(title, news.copy(title = title).displayTitle)
            val stacked = news.copy(title = "【快讯】$title")
            assertEquals(title, stacked.displayTitle)
            assertEquals(stacked.title, stacked.originalTitleForDisclosure)
        }
    }

    @Test
    fun stripsStackedPrefixesWithDifferentSpacingAndPunctuation() {
        val item = news.copy(title = "　【快讯】 财联社 １１ 月 ２５ 日电, 传闻: 独家 ： ${news.title}")

        assertEquals(news.title, item.displayTitle)
    }

    @Test
    fun keepsNonPrefixTextAndAvoidsAnEmptyTitle() {
        listOf("市场传闻：收购谈判进入新阶段", "传闻仍待证实", "【快讯】", "财联社11月25日电，")
            .forEach { title -> assertEquals(title, news.copy(title = title).displayTitle) }
    }

    @Test
    fun disclosesTheUnmodifiedOriginalTitle() {
        val raw = "财联社11月25日电，${news.title}"
        val original = "  【Exclusive】 Global Payments acquisition talks  "
        val item = news.copy(title = raw)

        assertEquals(raw, item.originalTitleForDisclosure)
        assertEquals(original, item.copy(titleOriginal = original).originalTitleForDisclosure)
        assertNull(news.originalTitleForDisclosure)
    }

    @Test
    fun boyaFlashUsesTheEventHeadingAndMovesTheBodyIntoAnEmptySummary() {
        val heading = "博雅生物：公司静注人免疫球蛋白先后获得巴基斯坦、多米尼加的产品注册证书"
        val body = "有投资者向博雅生物（300294.SZ）提问，公司和Aisapak在巴基斯坦投资2.35亿美元血浆制品合作项目出资比例是怎么分配的？"
        val original = "【快讯】财联社11月25日电，【$heading】$body"
        val item = news.copy(title = original, summary = "  ")
        assertEquals(heading, item.displayTitle)
        assertEquals(body, headlineText(item.title, item.summary).summary)
        assertEquals(original, item.originalTitleForDisclosure)
    }

    @Test
    fun lenovoFlashKeepsTheSuppliedSummaryAndTheOriginalDisclosure() {
        val heading = "联想刘军：AI PC将成为算力基础设施重要组成部分"
        val body = "11月24日，联想中国举行FY2026/2027财年上半年总结会。会上披露，联想AI PC累计销量突破700万台，AI PC在消费PC销售额中的占比突破60%。"
        val summary = "联想中国举行半财年总结会。"
        val original = "【$heading】$body"
        assertEquals(NewsHeadlineText(heading, summary), headlineText(original, summary))
        val normalized = news.copy(title = heading, titleOriginal = original, summary = summary)
        assertEquals(NewsHeadlineText(heading, summary), headlineText(normalized.title, normalized.summary))
        assertEquals(original, normalized.originalTitleForDisclosure)
        val unbracketed = "$heading。$body"
        assertEquals(unbracketed, news.copy(title = unbracketed).displayTitle)
        assertEquals(3, headlineText(unbracketed).cardMaxLines)
    }

    @Test
    fun thresholdsApplyAfterKnownLabelsAndCountWholeCharacters() {
        val atSixty = "【事件】" + "文".repeat(56)
        assertEquals(atSixty, headlineText("【快讯】$atSixty").title)
        assertEquals("事件", headlineText(atSixty + "文").title)
        val atEighty = "字".repeat(79) + "𠀀"
        assertEquals(Int.MAX_VALUE, headlineText(atEighty).cardMaxLines)
        assertEquals(3, headlineText(atEighty + "字").cardMaxLines)
        val labelOnly = "【公司公告】" + "文".repeat(81)
        assertEquals("文".repeat(81), headlineText(labelOnly).title)
        assertNull(headlineText(labelOnly).summary)
    }

    @Test
    fun cardSuppressesNearIdenticalReasonsAndKeepsIndependentExplanations() {
        val summary = "本季度公司海外订单明显增长，带动经营利润持续改善。"
        assertTrue(repeatsSummary(summary, "本季度公司海外订单明显增长 带动经营利润持续改善"))
        assertTrue(repeatsSummary(summary, "海外订单明显增长"))
        assertTrue(repeatsSummary(summary, "本季度公司海外订单明显增长，带动经营利润显著改善。"))
        assertFalse(repeatsSummary(summary, "汇率变化可能对下一季现金流造成压力。"))
        assertFalse(repeatsSummary("订单", summary))
        assertFalse(repeatsSummary(null, summary))
    }

    private val news = NewsItem(
        id = "article",
        title = "收购谈判仍在继续",
        sourceName = "财联社",
        publishedAt = "2026-11-25T12:00:00Z",
        isRumor = true,
        verificationStatus = VerificationStatus.UNVERIFIED,
        impactScore = 45.0,
        signal = Signal.NEUTRAL,
        reason = "独立来源尚未证实。",
        instruments = emptyList(),
    )
}
