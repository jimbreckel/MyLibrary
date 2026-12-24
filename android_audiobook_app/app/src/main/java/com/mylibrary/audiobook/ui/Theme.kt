package com.mylibrary.audiobook.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object MyLibColors {
    val BgDeep = Color(0xFF020617)
    val BgSurface = Color(0xFF0F172A)
    val BgCard = Color(0xFF1E293B)
    val BgCardHighlight = Color(0xFF281E42)
    val PurplePrimary = Color(0xFFA855F7)
    val PurpleLight = Color(0xFFC084FC)
    val PurpleSoft = Color(0xFFE9D5FF)
    val SkyAccent = Color(0xFF38BDF8)
    val SkyLight = Color(0xFF7DD3FC)
    val Emerald = Color(0xFF4ADE80)
    val Amber = Color(0xFFFBBF24)
    val Rose = Color(0xFFFDA4AF)
    val TextPrimary = Color(0xFFF8FAFC)
    val TextSecondary = Color(0xFFCBD5E1)
    val TextMuted = Color(0xFF94A3B8)
    val BorderSubtle = Color(0x26FFFFFF)
}

private val DarkColors = darkColorScheme(
    primary = MyLibColors.PurplePrimary,
    onPrimary = Color.White,
    secondary = MyLibColors.SkyAccent,
    onSecondary = MyLibColors.BgDeep,
    tertiary = MyLibColors.Emerald,
    background = MyLibColors.BgDeep,
    onBackground = MyLibColors.TextPrimary,
    surface = MyLibColors.BgSurface,
    onSurface = MyLibColors.TextPrimary,
    surfaceVariant = MyLibColors.BgCard,
    onSurfaceVariant = MyLibColors.TextSecondary,
    error = Color(0xFFF43F5E),
)

@Composable
fun MyLibraryAudioTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = DarkColors,
        content = content,
    )
}
