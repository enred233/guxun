package com.yupan.stocknews.ui.market

import org.junit.Assert.assertEquals
import org.junit.Test

class SearchResultDescriptionTest {
    @Test
    fun onlyEligibleUnselectedResultsAnnounceTheAddAction() {
        assertEquals("将腾讯控股加入自选", watchlistButtonDescription("腾讯控股", selected = false, eligible = true))
        assertEquals("示例股票无法加入自选", watchlistButtonDescription("示例股票", selected = false, eligible = false))
    }

    @Test
    fun membershipIsAnnouncedEvenWhenTheStockIsNoLongerEligible() {
        for (eligible in listOf(true, false)) {
            assertEquals("示例股票已在自选", watchlistButtonDescription("示例股票", selected = true, eligible = eligible))
        }
    }
}
