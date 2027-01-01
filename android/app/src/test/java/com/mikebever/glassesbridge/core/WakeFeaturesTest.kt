package com.mikebever.glassesbridge.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WakeFeaturesTest {
  /** Records what the detector feeds each net; the score is the last embedding's first value. */
  private class FakeNets : WakeNets {
    val melInputs = ArrayList<FloatArray>()
    var lastWindow: Array<FloatArray> = emptyArray()
    var lastEmbeddings: Array<FloatArray> = emptyArray()

    override fun mel(samples: FloatArray): Array<FloatArray> {
      melInputs += samples
      return Array(8) { FloatArray(WakeFeatures.MEL_BINS) { samples.last() } }
    }

    override fun embed(window: Array<FloatArray>): FloatArray {
      lastWindow = window
      return FloatArray(WakeFeatures.EMBEDDING) { window.last()[0] }
    }

    override fun score(embeddings: Array<FloatArray>): Float {
      lastEmbeddings = embeddings
      return embeddings.last()[0]
    }
  }

  private fun chunk(v: Short) = ShortArray(WakeFeatures.CHUNK) { v }

  @Test
  fun streamsWithThirtyMsOfContextAndFixedWindows() {
    val nets = FakeNets()
    val f = WakeFeatures(nets)
    assertNull(f.push(chunk(10))) // warming up: 1280 of 1760 samples
    val s = f.push(chunk(20))
    assertEquals(1, nets.melInputs.size)
    val input = nets.melInputs[0]
    assertEquals(1760, input.size)
    assertEquals(10f, input[0]) // the 480 samples before this chunk...
    assertEquals(20f, input[480]) // ...then the new chunk
    assertEquals(76, nets.lastWindow.size)
    assertEquals(16, nets.lastEmbeddings.size)
    // mel frames are scaled like openWakeWord: x / 10 + 2
    assertEquals(20f / 10f + 2f, s!!, 1e-6f)
  }

  @Test
  fun triggerFiresOnceThenCoolsDown() {
    val t = WakeTrigger(0.5f, cooldownChunks = 3)
    assertFalse(t.check(0.2f))
    assertTrue(t.check(0.9f))
    assertFalse(t.check(0.9f))
    assertFalse(t.check(0.9f))
    assertFalse(t.check(0.9f))
    assertTrue(t.check(0.9f))
    assertFalse(WakeTrigger().check(null))
  }

  @Test
  fun questionEndsAfterAPause() {
    val q = QuestionRecorder(waitChunks = 10, pauseChunks = 3, maxChunks = 100)
    repeat(2) { assertFalse(q.push(chunk(20))) } // quiet room
    repeat(5) { assertFalse(q.push(chunk(3000))) } // talking
    assertFalse(q.push(chunk(20)))
    assertFalse(q.push(chunk(20)))
    assertTrue(q.push(chunk(20)))
    assertTrue(q.spoke)
    assertEquals(10 * WakeFeatures.CHUNK, q.samples().size)
  }

  @Test
  fun silenceAfterTheWakeWordGivesUp() {
    val q = QuestionRecorder(waitChunks = 4, pauseChunks = 3, maxChunks = 100)
    repeat(3) { assertFalse(q.push(chunk(20))) }
    assertTrue(q.push(chunk(20)))
    assertFalse(q.spoke)
  }

  @Test
  fun wavHeader() {
    val w = Wav.of(ShortArray(16000))
    assertEquals(44 + 32000, w.size)
    assertEquals("RIFF", String(w, 0, 4))
    assertEquals("WAVE", String(w, 8, 4))
  }
}
