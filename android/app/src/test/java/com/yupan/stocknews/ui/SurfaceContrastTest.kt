package com.yupan.stocknews.ui

import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import com.yupan.stocknews.ui.theme.readableSurfaceText
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class SurfaceContrastTest {
    @Test
    fun lowContrastSurfaceRolesAreReadableOnEveryLayer() {
        for (scheme in listOf(lightColorScheme(), darkColorScheme())) {
            val muted = scheme.copy(
                background = scheme.surface, onBackground = scheme.surface,
                onSurface = scheme.surface, onSurfaceVariant = scheme.surfaceContainer,
            )
            val adjusted = muted.readableSurfaceText()
            for (surface in listOf(adjusted.surface, adjusted.surfaceContainerLow, adjusted.surfaceContainer)) {
                for (text in listOf(adjusted.onSurface, adjusted.onSurfaceVariant, adjusted.onBackground)) {
                    val a = surface.luminance()
                    val b = text.luminance()
                    assertTrue((maxOf(a, b) + 0.05f) / (minOf(a, b) + 0.05f) >= 4.5f)
                }
            }
        }
    }

    @Test
    fun readableWallpaperTextKeepsItsHue() {
        val scheme = lightColorScheme(onSurface = Color(0xFF1B2030), onSurfaceVariant = Color(0xFF36485A))
        assertSame(scheme, scheme.readableSurfaceText())
    }
}
