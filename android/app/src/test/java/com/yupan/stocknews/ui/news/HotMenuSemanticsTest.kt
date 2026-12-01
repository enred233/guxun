package com.yupan.stocknews.ui.news

import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsConfiguration
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.state.ToggleableState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class HotMenuSemanticsTest {
    @Test
    fun filterRowsExposeTheSwitchStateWithoutAddingAnotherClickAction() {
        for ((checked, expected) in listOf(false to ToggleableState.Off, true to ToggleableState.On)) {
            val semantics = SemanticsConfiguration().apply { hotFilterSwitch(checked) }

            assertEquals(Role.Switch, semantics[SemanticsProperties.Role])
            assertEquals(expected, semantics[SemanticsProperties.ToggleableState])
            assertFalse(SemanticsActions.OnClick in semantics)
        }
    }

    @Test
    fun sortRowsExposeWhetherTheRadioOptionIsSelected() {
        for (isSelected in listOf(false, true)) {
            val semantics = SemanticsConfiguration().apply { hotSortOption(isSelected) }

            assertEquals(Role.RadioButton, semantics[SemanticsProperties.Role])
            assertEquals(isSelected, semantics[SemanticsProperties.Selected])
            assertFalse(SemanticsActions.OnClick in semantics)
        }
    }
}
