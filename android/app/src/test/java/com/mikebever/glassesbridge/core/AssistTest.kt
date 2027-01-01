package com.mikebever.glassesbridge.core

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AssistTest {
  private val choices = listOf(AiChoice("claude", "Claude"), AiChoice("gpt", "GPT"), AiChoice("local", "the local model"))

  @Test
  fun knowsWhenTheGlassesHeardAnAiByName() {
    assertTrue(Assist.addressed("Ask Claude what this is", choices))
    assertTrue(Assist.addressed("use GPT", choices))
    assertTrue(Assist.addressed("hey, switch to claude", choices))
    assertTrue(Assist.addressed("Claude, how tall is this tree?", choices))
    assertFalse(Assist.addressed("tell me about claude shannon", choices))
    assertFalse(Assist.addressed("list it", choices))
    assertFalse(Assist.addressed("ask claude", emptyList()))
  }

  @Test
  fun parsesReplies() {
    val r = Assist.parseReply("""{"heard":"what is this","assistant":"claude","say":"Claude","need_photo":true}""")
    assertTrue(r.needPhoto)
    assertEquals("Claude", r.say)
    assertEquals("EVO-X1 sent an answer I couldn't read.", Assist.parseReply("nope").error)
    val (cur, list) = Assist.parseChoices("""{"current":"gpt","choices":[{"name":"gpt","say":"GPT","vision":true}]}""")
    assertEquals("gpt", cur)
    assertEquals(listOf(AiChoice("gpt", "GPT")), list)
  }

  @Test
  fun buildsTurnBodies() {
    val o = JSONObject(Assist.turnBody("hi", byteArrayOf(1, 2), null))
    assertEquals("hi", o.getString("text"))
    assertEquals("AQI=", o.getString("audio_wav_b64"))
    assertFalse(o.has("photo_b64"))
  }
}
