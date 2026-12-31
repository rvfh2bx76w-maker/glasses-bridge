package com.mikebever.glassesbridge.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val Sky = Color(0xFF38BDF8)
val Good = Color(0xFF34D399)
val Warn = Color(0xFFFBBF24)
val Bad = Color(0xFFF87171)
val LiveRed = Color(0xFFEF4444)

private val scheme =
    darkColorScheme(
        primary = Sky,
        onPrimary = Color(0xFF04131F),
        secondary = Color(0xFFA78BFA),
        background = Color(0xFF0B1220),
        onBackground = Color(0xFFE5E7EB),
        surface = Color(0xFF111827),
        onSurface = Color(0xFFE5E7EB),
        surfaceVariant = Color(0xFF1F2937),
        onSurfaceVariant = Color(0xFF9CA3AF),
        error = Bad,
    )

@Composable
fun GlassesTheme(content: @Composable () -> Unit) {
  MaterialTheme(colorScheme = scheme, content = content)
}
