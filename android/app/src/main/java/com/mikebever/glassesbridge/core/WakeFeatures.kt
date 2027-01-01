package com.mikebever.glassesbridge.core

/**
 * The three networks of an openWakeWord-style detector (melspectrogram, shared speech embedding,
 * phrase classifier). TFLite runs them on the phone; tests use fakes.
 */
interface WakeNets {
  /** [samples] (16 kHz audio at int16 scale, as floats) -> raw mel frames, each [MEL_BINS]. */
  fun mel(samples: FloatArray): Array<FloatArray>

  /** [MEL_WINDOW][MEL_BINS] scaled mel frames -> one [EMBEDDING] vector. */
  fun embed(window: Array<FloatArray>): FloatArray

  /** [EMB_WINDOW][EMBEDDING] embeddings -> phrase score, 0..1. */
  fun score(embeddings: Array<FloatArray>): Float

  fun close() {}
}

/**
 * Streaming features for the wake word: feed 80 ms chunks, get a score per chunk.
 *
 * Each chunk is run through the mel net together with the 30 ms before it (8 new mel frames per
 * chunk); the last 76 mel frames make one embedding; the last 16 embeddings are scored. Our own
 * implementation of the published openWakeWord design (checked against its models on EVO-X1:
 * 0.998 on "Hey Jarvis", under 0.09 on other speech).
 */
class WakeFeatures(private val nets: WakeNets) {
  private val raw = FloatArray(CHUNK + CONTEXT)
  private var filled = 0
  private val mels = ArrayDeque<FloatArray>()
  private val embs = ArrayDeque<FloatArray>()

  init {
    reset()
  }

  /** Clears the history (after a wake, so the same phrase doesn't fire twice). */
  fun reset() {
    raw.fill(0f)
    filled = 0
    mels.clear()
    embs.clear()
    repeat(MEL_WINDOW) { mels.addLast(FloatArray(MEL_BINS) { 1f }) }
    repeat(EMB_WINDOW) { embs.addLast(FloatArray(EMBEDDING)) }
  }

  /** One 80 ms chunk ([CHUNK] samples). Returns the phrase score, or null while warming up. */
  fun push(chunk: ShortArray): Float? {
    require(chunk.size == CHUNK) { "chunk must be $CHUNK samples" }
    System.arraycopy(raw, CHUNK, raw, 0, CONTEXT)
    for (i in 0 until CHUNK) raw[CONTEXT + i] = chunk[i].toFloat()
    filled = minOf(filled + CHUNK, raw.size)
    if (filled < raw.size) return null
    for (frame in nets.mel(raw.copyOf())) {
      mels.addLast(FloatArray(MEL_BINS) { i -> frame[i] / 10f + 2f })
    }
    while (mels.size > MEL_WINDOW) mels.removeFirst()
    embs.addLast(nets.embed(mels.toTypedArray()))
    while (embs.size > EMB_WINDOW) embs.removeFirst()
    return nets.score(embs.toTypedArray())
  }

  companion object {
    const val RATE = 16_000
    const val CHUNK = 1280 // 80 ms
    const val CONTEXT = 480 // 3 mel hops of 160 samples
    const val MEL_BINS = 32
    const val MEL_WINDOW = 76
    const val EMBEDDING = 96
    const val EMB_WINDOW = 16
  }
}

/** Fires once when the score crosses the threshold, then stays quiet for [cooldownChunks]. */
class WakeTrigger(var threshold: Float = 0.5f, private val cooldownChunks: Int = 25) {
  private var quiet = 0

  fun check(score: Float?): Boolean {
    if (quiet > 0) {
      quiet--
      return false
    }
    if (score == null || score < threshold) return false
    quiet = cooldownChunks
    return true
  }
}

/**
 * Collects the question spoken after the wake word, from the same phone mic, until a pause.
 * Energy based: speech is a chunk clearly louder than the quiet before it.
 */
class QuestionRecorder(
    private val waitChunks: Int = 50, // 4 s to start talking
    private val pauseChunks: Int = 11, // ~0.9 s of quiet ends it
    private val maxChunks: Int = 125, // 10 s at most
) {
  private val pcm = ArrayList<ShortArray>()
  private var noise = -1.0
  private var heardSpeech = false
  private var quietRun = 0

  val spoke: Boolean
    get() = heardSpeech

  /** Returns true when the question is over (pause after speech, no speech at all, or too long). */
  fun push(chunk: ShortArray): Boolean {
    pcm += chunk.copyOf()
    val level = rms(chunk)
    if (noise < 0) noise = level
    val speech = level > maxOf(noise * 3.0, 350.0)
    if (speech) {
      heardSpeech = true
      quietRun = 0
    } else {
      noise = noise * 0.9 + level * 0.1
      if (heardSpeech) quietRun++
    }
    return when {
      heardSpeech && quietRun >= pauseChunks -> true
      !heardSpeech && pcm.size >= waitChunks -> true
      else -> pcm.size >= maxChunks
    }
  }

  fun samples(): ShortArray {
    val out = ShortArray(pcm.sumOf { it.size })
    var at = 0
    for (c in pcm) {
      System.arraycopy(c, 0, out, at, c.size)
      at += c.size
    }
    return out
  }

  companion object {
    fun rms(chunk: ShortArray): Double {
      var sum = 0.0
      for (s in chunk) sum += s.toDouble() * s
      return kotlin.math.sqrt(sum / chunk.size.coerceAtLeast(1))
    }
  }
}

/** 16 kHz mono 16-bit PCM as a WAV file. */
object Wav {
  fun of(samples: ShortArray, rate: Int = WakeFeatures.RATE): ByteArray {
    val data = samples.size * 2
    val b = java.nio.ByteBuffer.allocate(44 + data).order(java.nio.ByteOrder.LITTLE_ENDIAN)
    b.put("RIFF".toByteArray()).putInt(36 + data).put("WAVE".toByteArray())
    b.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate * 2).putShort(2).putShort(16)
    b.put("data".toByteArray()).putInt(data)
    for (s in samples) b.putShort(s)
    return b.array()
  }
}
