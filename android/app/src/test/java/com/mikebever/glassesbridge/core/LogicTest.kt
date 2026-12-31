package com.mikebever.glassesbridge.core

import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LogicTest {
  @Test
  fun backoffDoublesAndCaps() {
    val b = Backoff(baseMs = 1000, maxMs = 8000, jitter = 0.0)
    assertEquals(listOf(1000L, 2000L, 4000L, 8000L, 8000L), List(5) { b.next() })
    b.reset()
    assertEquals(1000L, b.next())
  }

  @Test
  fun backoffJitterStaysInRange() {
    val b = Backoff(baseMs = 1000, maxMs = 30_000, jitter = 0.2, random = Random(7))
    repeat(20) {
      val expected = minOf(30_000.0, 1000.0 * Math.pow(2.0, it.toDouble()))
      val v = b.next()
      assertTrue("attempt $it gave $v", v >= (expected * 0.8).toLong() - 1 && v <= minOf(30_000L, (expected * 1.2).toLong() + 1))
    }
  }

  @Test
  fun jpegSizingFitsLongSide() {
    assertEquals(432 to 768, JpegSizing.fit(504, 896))
    assertEquals(432 to 768, JpegSizing.fit(720, 1280))
    assertEquals(768 to 432, JpegSizing.fit(1280, 720))
    assertEquals(360 to 640, JpegSizing.fit(360, 640)) // never upscales
    assertEquals(768 to 1, JpegSizing.fit(4000, 2))
  }

  @Test
  fun serverUrlNormalizes() {
    assertEquals("wss://evo-x1.taild0def2.ts.net:8796", ServerUrl.normalize("evo-x1.taild0def2.ts.net"))
    assertEquals("wss://evo-x1.taild0def2.ts.net:8796", ServerUrl.normalize(" https://evo-x1.taild0def2.ts.net:8796/ "))
    assertEquals("wss://host:9000", ServerUrl.normalize("wss://host:9000/live"))
    assertEquals("ws://100.1.2.3:8796", ServerUrl.normalize("ws://100.1.2.3"))
    assertNull(ServerUrl.normalize(""))
    assertNull(ServerUrl.normalize("ftp://x"))
    assertNull(ServerUrl.normalize("host:99999"))
    assertNull(ServerUrl.normalize("user@host"))
    assertEquals("https://h:1/health", ServerUrl.https("wss://h:1", "/health"))
    assertEquals("wss://h:1/live", ServerUrl.socket("wss://h:1", "/live"))
  }

  @Test
  fun localCommands() {
    assertEquals(LocalCommand.GO_LIVE, LocalCommands.match("Go live"))
    assertEquals(LocalCommand.GO_LIVE, LocalCommands.match("start live."))
    assertEquals(LocalCommand.STOP_LIVE, LocalCommands.match("Stop live"))
    assertEquals(LocalCommand.STOP_LIVE, LocalCommands.match("okay end live"))
    assertNull(LocalCommands.match("list it"))
    assertNull(LocalCommands.match("I want to go live in a different city someday soon"))
    assertTrue(LocalCommands.endsWithStopLive("thanks that's all, stop live"))
    assertFalse(LocalCommands.endsWithStopLive("stop live music from playing in the other room now"))
  }
}
