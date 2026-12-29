package com.mylibrary.video.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val Slate950 = Color(0xFF020617)
val Slate900 = Color(0xFF0F172A)
val Slate800 = Color(0xFF1E293B)
val Slate400 = Color(0xFF94A3B8)
val Sky400 = Color(0xFF38BDF8)
val Sky300 = Color(0xFF7DD3FC)
val Emerald400 = Color(0xFF34D399)
val Amber400 = Color(0xFFFBBF24)
val Rose400 = Color(0xFFFB7185)

private val VideoDarkScheme = darkColorScheme(
    primary = Sky400,
    onPrimary = Slate950,
    secondary = Emerald400,
    onSecondary = Slate950,
    tertiary = Amber400,
    background = Slate950,
    onBackground = Color(0xFFF8FAFC),
    surface = Slate900,
    onSurface = Color(0xFFF1F5F9),
    surfaceVariant = Slate800,
    onSurfaceVariant = Color(0xFFCBD5E1),
    error = Rose400,
)

@Composable
fun MyLibraryVideoTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = VideoDarkScheme,
        content = content,
    )
}
