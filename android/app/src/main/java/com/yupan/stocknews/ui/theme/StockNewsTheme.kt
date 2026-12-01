package com.yupan.stocknews.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import com.yupan.stocknews.data.ThemeMode

private val stockTypography = Typography().run {
    copy(
        titleMedium = titleMedium.copy(fontWeight = FontWeight.SemiBold, fontFeatureSettings = "tnum"),
        titleSmall = titleSmall.copy(fontFeatureSettings = "tnum"),
        bodyLarge = bodyLarge.copy(fontFeatureSettings = "tnum"),
        bodyMedium = bodyMedium.copy(fontFeatureSettings = "tnum"),
        bodySmall = bodySmall.copy(fontFeatureSettings = "tnum"),
        labelLarge = labelLarge.copy(fontFeatureSettings = "tnum"),
        labelMedium = labelMedium.copy(fontFeatureSettings = "tnum"),
        labelSmall = labelSmall.copy(fontFeatureSettings = "tnum"),
    )
}

private val BrandLight = lightColorScheme(
    primary = Color(0xFF3C4BC2), onPrimary = Color.White,
    primaryContainer = Color(0xFFDFE3FF), onPrimaryContainer = Color(0xFF141A67),
    inversePrimary = Color(0xFFBBC3FF),
    secondary = Color(0xFF565D84), onSecondary = Color.White,
    secondaryContainer = Color(0xFFE0E4FA), onSecondaryContainer = Color(0xFF252C49),
    tertiary = Color(0xFF7A510F), onTertiary = Color.White,
    tertiaryContainer = Color(0xFFFFDEA9), onTertiaryContainer = Color(0xFF412809),
    background = Color(0xFFFBF8FF), onBackground = Color(0xFF1A1B25),
    surface = Color(0xFFFBF8FF), onSurface = Color(0xFF1A1B25),
    surfaceVariant = Color(0xFFE4E3EF), onSurfaceVariant = Color(0xFF464754),
    surfaceDim = Color(0xFFDCD9E5), surfaceBright = Color(0xFFFBF8FF),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color(0xFFF6F3FC),
    surfaceContainer = Color(0xFFF0EDF7), surfaceContainerHigh = Color(0xFFEAE7F2),
    surfaceContainerHighest = Color(0xFFE4E2ED),
    surfaceTint = Color(0xFF3C4BC2),
    inverseSurface = Color(0xFF2F303A), inverseOnSurface = Color(0xFFF3F0FA),
    outline = Color(0xFF767684), outlineVariant = Color(0xFFC7C6D4),
    error = Color(0xFFB3261E), onError = Color.White,
    errorContainer = Color(0xFFFFDAD6), onErrorContainer = Color(0xFF410002),
    scrim = Color.Black,
)

private val BrandDark = darkColorScheme(
    primary = Color(0xFFBBC3FF), onPrimary = Color(0xFF232D83),
    primaryContainer = Color(0xFF344099), onPrimaryContainer = Color(0xFFDFE3FF),
    inversePrimary = Color(0xFF3C4BC2),
    secondary = Color(0xFFBFC6ED), onSecondary = Color(0xFF2B3150),
    secondaryContainer = Color(0xFF3E4567), onSecondaryContainer = Color(0xFFE0E4FA),
    tertiary = Color(0xFFFFC874), onTertiary = Color(0xFF442B09),
    tertiaryContainer = Color(0xFF5E4015), onTertiaryContainer = Color(0xFFFFDEA9),
    background = Color(0xFF13131B), onBackground = Color(0xFFE7E4EF),
    surface = Color(0xFF13131B), onSurface = Color(0xFFE7E4EF),
    surfaceVariant = Color(0xFF464754), onSurfaceVariant = Color(0xFFC7C6D4),
    surfaceDim = Color(0xFF13131B), surfaceBright = Color(0xFF3B3A45),
    surfaceContainerLowest = Color(0xFF0E0E16), surfaceContainerLow = Color(0xFF1A1B25),
    surfaceContainer = Color(0xFF1E1F2A), surfaceContainerHigh = Color(0xFF292934),
    surfaceContainerHighest = Color(0xFF34343F),
    surfaceTint = Color(0xFFBBC3FF),
    inverseSurface = Color(0xFFE7E4EF), inverseOnSurface = Color(0xFF2F303A),
    outline = Color(0xFF9190A0), outlineVariant = Color(0xFF464754),
    error = Color(0xFFFFB4AB), onError = Color(0xFF690005),
    errorContainer = Color(0xFF93000A), onErrorContainer = Color(0xFFFFDAD6),
    scrim = Color.Black,
)

@Immutable
data class MarketColors(
    val up: Color,
    val down: Color,
    val flat: Color,
    val upContainer: Color,
    val downContainer: Color,
    val flatContainer: Color,
)

internal fun marketColors(dark: Boolean, redUp: Boolean): MarketColors {
    val red = if (dark) Color(0xFFF4AAB3) else Color(0xFFA62840)
    val green = if (dark) Color(0xFF97D2B5) else Color(0xFF166A4A)
    val redContainer = if (dark) Color(0xFF482832) else Color(0xFFFFE5E8)
    val greenContainer = if (dark) Color(0xFF203C32) else Color(0xFFDDF4E7)
    return MarketColors(
        up = if (redUp) red else green,
        down = if (redUp) green else red,
        flat = if (dark) Color(0xFFC8C6D3) else Color(0xFF555565),
        upContainer = if (redUp) redContainer else greenContainer,
        downContainer = if (redUp) greenContainer else redContainer,
        flatContainer = if (dark) Color(0xFF383743) else Color(0xFFECEAF3),
    )
}

val LocalMarketColors = staticCompositionLocalOf { marketColors(dark = false, redUp = true) }

@Composable
fun isDarkTheme(theme: ThemeMode): Boolean = when (theme) {
    ThemeMode.SYSTEM -> isSystemInDarkTheme()
    ThemeMode.LIGHT -> false
    ThemeMode.DARK -> true
}

internal fun ColorScheme.readableSurfaceText(): ColorScheme {
    val surfaces = listOf(surface, surfaceContainerLow, surfaceContainer).map { it.luminance() }
    fun minContrast(text: Color): Float {
        val foreground = text.luminance()
        return surfaces.minOf { background ->
            (maxOf(foreground, background) + 0.05f) / (minOf(foreground, background) + 0.05f)
        }
    }
    val body = when {
        minContrast(onSurface) >= 4.5f -> onSurface
        minContrast(Color.Black) > minContrast(Color.White) -> Color.Black
        else -> Color.White
    }
    val secondary = if (minContrast(onSurfaceVariant) >= 4.5f) onSurfaceVariant else body
    val pageText = if (background == surface && minContrast(onBackground) < 4.5f) body else onBackground
    if (body == onSurface && secondary == onSurfaceVariant && pageText == onBackground) return this
    return copy(onSurface = body, onSurfaceVariant = secondary, onBackground = pageText)
}

@Composable
fun StockNewsTheme(
    theme: ThemeMode = ThemeMode.SYSTEM,
    dynamicColor: Boolean = true,
    redUp: Boolean = true,
    content: @Composable () -> Unit,
) {
    val dark = isDarkTheme(theme)
    val scheme = when {
        dynamicColor && Build.VERSION.SDK_INT >= 31 -> {
            val context = LocalContext.current
            val dynamic = if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
            remember(dynamic) { dynamic.readableSurfaceText() }
        }
        dark -> BrandDark
        else -> BrandLight
    }
    CompositionLocalProvider(LocalMarketColors provides marketColors(dark, redUp)) {
        MaterialTheme(colorScheme = scheme, typography = stockTypography, content = content)
    }
}
