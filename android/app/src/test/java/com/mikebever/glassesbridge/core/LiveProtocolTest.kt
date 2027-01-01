package com.mikebever.glassesbridge.core

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LiveProtocolTest {
  @Test
  fun parsesEveryServerMessage() {
    assertEquals(LiveEvent.Ready("gemini-4-live", "Aoede"),
        LiveProtocol.parse("""{"type":"ready","model":"gemini-4-live","voice":"Aoede"}"""))
    assertEquals(LiveEvent.Transcript("user", " hello"),
        LiveProtocol.parse("""{"type":"transcript","role":"user","text":" hello"}"""))
    assertEquals(LiveEvent.Interrupted, LiveProtocol.parse("""{"type":"interrupted"}"""))
    assertEquals(LiveEvent.TurnComplete, LiveProtocol.parse("""{"type":"turn_complete"}"""))
    assertEquals(LiveEvent.Tool("read_screen", "done", "reading the screen"),
        LiveProtocol.parse("""{"type":"tool","name":"read_screen","status":"done","summary":"reading the screen"}"""))
    assertEquals(LiveEvent.Error("Gemini Live ended: x"),
        LiveProtocol.parse("""{"type":"error","message":"Gemini Live ended: x"}"""))
    assertEquals(LiveEvent.GoAway("10s"), LiveProtocol.parse("""{"type":"go_away","detail":"10s"}"""))
    assertEquals(LiveEvent.Stopped, LiveProtocol.parse("""{"type":"stopped"}"""))
    assertEquals(LiveEvent.Resumed, LiveProtocol.parse("""{"type":"resumed"}"""))
    assertEquals(LiveEvent.Unknown("later"), LiveProtocol.parse("""{"type":"later"}"""))
    assertNull(LiveProtocol.parse("not json"))
    assertNull(LiveProtocol.parse("""{"no":"type"}"""))
  }

  @Test
  fun tagsBinaryMessages() {
    assertArrayEquals(byteArrayOf(1, 5, 6), LiveProtocol.mic(byteArrayOf(5, 6)))
    assertArrayEquals(byteArrayOf(1, 6), LiveProtocol.mic(byteArrayOf(5, 6, 7), 1, 1))
    assertArrayEquals(byteArrayOf(2, 9), LiveProtocol.frame(byteArrayOf(9)))
    assertArrayEquals(byteArrayOf(7, 8), LiveProtocol.voice(byteArrayOf(3, 7, 8)))
    assertNull(LiveProtocol.voice(byteArrayOf(2, 7)))
    assertNull(LiveProtocol.voice(byteArrayOf(3)))
  }

  @Test
  fun textMessagesMatchServer() {
    assertEquals("start", JSONObject(LiveProtocol.startMessage()).getString("type"))
    assertEquals("stop", JSONObject(LiveProtocol.stopMessage()).getString("type"))
    val t = JSONObject(LiveProtocol.textMessage("hi"))
    assertEquals("text", t.getString("type"))
    assertEquals("hi", t.getString("text"))
  }

  @Test
  fun transcriptJoinsPiecesPerRole() {
    val log = TranscriptLog()
    log.add("user", "What")
    log.add("user", " is this")
    log.add("model", "It's")
    log.add("model", " a cup.")
    log.closeOpen()
    log.add("user", "Thanks")
    val lines = log.all
    assertEquals(3, lines.size)
    assertEquals("What is this", lines[0].text)
    assertEquals("It's a cup.", lines[1].text)
    assertTrue(lines[1].done)
    assertEquals("Thanks", log.openText("user"))
  }

  @Test
  fun envelopeRoundTrips() {
    val s = Envelope.build("screen.capture", JSONObject().put("seconds", 2), id = "x", ts = 5)
    val o = JSONObject(s)
    assertEquals(1, o.getInt("v"))
    assertEquals("x", o.getString("id"))
    val p = Envelope.parse(s)!!
    assertEquals("screen.capture", p.type)
    assertEquals(2, p.payload.getInt("seconds"))
    assertNull(Envelope.parse("[]"))
  }
}
