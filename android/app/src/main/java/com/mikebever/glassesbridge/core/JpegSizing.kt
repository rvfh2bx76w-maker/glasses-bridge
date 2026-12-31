package com.mikebever.glassesbridge.core

/** Size for Live stills: the long side at most [maxLongSide], aspect kept, never upscaled. */
object JpegSizing {
  const val LIVE_MAX_LONG_SIDE = 768
  const val LIVE_QUALITY = 70

  fun fit(width: Int, height: Int, maxLongSide: Int = LIVE_MAX_LONG_SIDE): Pair<Int, Int> {
    require(width > 0 && height > 0) { "empty image" }
    val long = maxOf(width, height)
    if (long <= maxLongSide) return width to height
    val scale = maxLongSide.toDouble() / long
    val w = Math.round(width * scale).toInt().coerceAtLeast(1)
    val h = Math.round(height * scale).toInt().coerceAtLeast(1)
    return w to h
  }
}
