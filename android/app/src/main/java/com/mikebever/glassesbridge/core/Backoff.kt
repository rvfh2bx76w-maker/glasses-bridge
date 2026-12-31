package com.mikebever.glassesbridge.core

import kotlin.random.Random

/** Reconnect delays: 1 s, 2 s, 4 s ... capped at [maxMs], with a little jitter so links don't stampede. */
class Backoff(
    private val baseMs: Long = 1_000,
    private val maxMs: Long = 30_000,
    private val factor: Double = 2.0,
    private val jitter: Double = 0.2,
    private val random: Random = Random.Default,
) {
  var attempts: Int = 0
    private set

  fun next(): Long {
    val raw = baseMs * Math.pow(factor, attempts.coerceAtMost(30).toDouble())
    val capped = raw.coerceAtMost(maxMs.toDouble())
    attempts++
    if (jitter <= 0.0) return capped.toLong()
    val spread = capped * jitter
    val value = capped - spread + random.nextDouble() * 2 * spread
    return value.toLong().coerceIn(1L, maxMs)
  }

  fun reset() {
    attempts = 0
  }
}
