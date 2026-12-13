package com.notistalker.mobile.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

@Immutable
data class NotistalkerColors(
    val success: Color,
    val successContainer: Color,
    val onSuccessContainer: Color,
    val warning: Color,
    val warningContainer: Color,
    val onWarningContainer: Color,
    val recalledAccent: Color,
    val recalledSurface: Color,
    val recalledBorder: Color,
    val unreadAccent: Color,
    val unreadSurface: Color,
    val bubbleSelf: Color,
    val onBubbleSelf: Color,
    val bubbleOther: Color,
    val onBubbleOther: Color,
    val cardBorder: Color,
    val surfaceElevated: Color,
    val shimmerBase: Color,
    val shimmerHighlight: Color,
    val isDark: Boolean,
)

private val LightExtendedColors = NotistalkerColors(
    success = Color(0xFF0E9F6E),
    successContainer = Color(0xFFE0F7EE),
    onSuccessContainer = Color(0xFF065F46),
    warning = Color(0xFFD97706),
    warningContainer = Color(0xFFFEF3C7),
    onWarningContainer = Color(0xFF78350F),
    recalledAccent = Color(0xFFE11D48),
    recalledSurface = Color(0xFFFFF1F2),
    recalledBorder = Color(0xFFFECDD3),
    unreadAccent = Color(0xFF0068FF),
    unreadSurface = Color(0xFFEAF2FF),
    bubbleSelf = Color(0xFFDCEBFF),
    onBubbleSelf = Color(0xFF0B2244),
    bubbleOther = Color(0xFFFFFFFF),
    onBubbleOther = Color(0xFF0F172A),
    cardBorder = Color(0xFFE5EBF3),
    surfaceElevated = Color(0xFFFFFFFF),
    shimmerBase = Color(0xFFE7EDF5),
    shimmerHighlight = Color(0xFFF4F7FB),
    isDark = false,
)

private val DarkExtendedColors = NotistalkerColors(
    success = Color(0xFF34D399),
    successContainer = Color(0xFF0F2E24),
    onSuccessContainer = Color(0xFFA7F3D0),
    warning = Color(0xFFFBBF24),
    warningContainer = Color(0xFF33260F),
    onWarningContainer = Color(0xFFFDE68A),
    recalledAccent = Color(0xFFFB7185),
    recalledSurface = Color(0xFF2B141B),
    recalledBorder = Color(0xFF6B2436),
    unreadAccent = Color(0xFF60A5FA),
    unreadSurface = Color(0xFF16253C),
    bubbleSelf = Color(0xFF1A365D),
    onBubbleSelf = Color(0xFFEBF4FF),
    bubbleOther = Color(0xFF17202E),
    onBubbleOther = Color(0xFFF1F5F9),
    cardBorder = Color(0xFF232F42),
    surfaceElevated = Color(0xFF1A2434),
    shimmerBase = Color(0xFF182231),
    shimmerHighlight = Color(0xFF243247),
    isDark = true,
)

val LocalNotistalkerColors = staticCompositionLocalOf { LightExtendedColors }

private val LightColors = lightColorScheme(
    primary = Color(0xFF0068FF),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFE5F0FF),
    onPrimaryContainer = Color(0xFF003B99),
    secondary = Color(0xFF475569),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFE9EFF6),
    onSecondaryContainer = Color(0xFF1E293B),
    background = Color(0xFFF3F6FB),
    onBackground = Color(0xFF0F172A),
    surface = Color(0xFFFFFFFF),
    onSurface = Color(0xFF0F172A),
    surfaceVariant = Color(0xFFEBF0F7),
    onSurfaceVariant = Color(0xFF64748B),
    outline = Color(0xFFCBD5E1),
    outlineVariant = Color(0xFFE2E8F0),
    error = Color(0xFFE11D48),
    onError = Color.White,
    errorContainer = Color(0xFFFFE4E6),
    onErrorContainer = Color(0xFF881337),
)

private val DarkColors = darkColorScheme(
    primary = Color(0xFF4F96FF),
    onPrimary = Color(0xFF041E49),
    primaryContainer = Color(0xFF152D52),
    onPrimaryContainer = Color(0xFFD6E6FF),
    secondary = Color(0xFF94A3B8),
    onSecondary = Color(0xFF0F172A),
    secondaryContainer = Color(0xFF1E293B),
    onSecondaryContainer = Color(0xFFE2E8F0),
    background = Color(0xFF0B1018),
    onBackground = Color(0xFFF1F5F9),
    surface = Color(0xFF131B27),
    onSurface = Color(0xFFF1F5F9),
    surfaceVariant = Color(0xFF1B2536),
    onSurfaceVariant = Color(0xFF94A3B8),
    outline = Color(0xFF334155),
    outlineVariant = Color(0xFF232F42),
    error = Color(0xFFFB7185),
    onError = Color(0xFF4C0519),
    errorContainer = Color(0xFF3B121D),
    onErrorContainer = Color(0xFFFFCCD5),
)

private val AppTypography = Typography(
    headlineMedium = TextStyle(
        fontSize = 26.sp,
        lineHeight = 32.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.5).sp,
    ),
    headlineSmall = TextStyle(
        fontSize = 22.sp,
        lineHeight = 28.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.3).sp,
        fontFeatureSettings = "tnum",
    ),
    titleLarge = TextStyle(
        fontSize = 19.sp,
        lineHeight = 25.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = (-0.2).sp,
    ),
    titleMedium = TextStyle(
        fontSize = 16.sp,
        lineHeight = 22.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = (-0.1).sp,
    ),
    titleSmall = TextStyle(
        fontSize = 14.5.sp,
        lineHeight = 20.sp,
        fontWeight = FontWeight.SemiBold,
    ),
    bodyLarge = TextStyle(
        fontSize = 15.sp,
        lineHeight = 22.sp,
        fontWeight = FontWeight.Normal,
    ),
    bodyMedium = TextStyle(
        fontSize = 14.5.sp,
        lineHeight = 21.sp,
        fontWeight = FontWeight.Normal,
    ),
    bodySmall = TextStyle(
        fontSize = 13.sp,
        lineHeight = 18.sp,
        fontWeight = FontWeight.Normal,
    ),
    labelLarge = TextStyle(
        fontSize = 14.sp,
        lineHeight = 18.sp,
        fontWeight = FontWeight.SemiBold,
    ),
    labelMedium = TextStyle(
        fontSize = 12.sp,
        lineHeight = 16.sp,
        fontWeight = FontWeight.SemiBold,
        fontFeatureSettings = "tnum",
    ),
    labelSmall = TextStyle(
        fontSize = 11.sp,
        lineHeight = 14.sp,
        fontWeight = FontWeight.Medium,
        fontFeatureSettings = "tnum",
    ),
)

@Composable
fun NotistalkerTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    val extendedColors = if (darkTheme) DarkExtendedColors else LightExtendedColors
    CompositionLocalProvider(LocalNotistalkerColors provides extendedColors) {
        MaterialTheme(
            colorScheme = if (darkTheme) DarkColors else LightColors,
            typography = AppTypography,
            content = content,
        )
    }
}
