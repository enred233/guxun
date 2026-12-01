package com.yupan.stocknews.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class LanPermissionPromptTest {
    @Test fun settingsDenialSuppressesAutomaticPromptAndAllowsExplicitRetry() {
        val prompt = LanPermissionPrompt()
        var launches = 0
        prompt.launch(automatic = false) { launches++ }
        // Denial sets needsLanPermission, including after a saved-state recreation.
        val restored = LanPermissionPrompt(prompt.attempted)
        restored.launch(automatic = true) { launches++ }
        assertEquals(1, launches)
        restored.launch(automatic = false) { launches++ }
        assertEquals(2, launches)
    }
}
