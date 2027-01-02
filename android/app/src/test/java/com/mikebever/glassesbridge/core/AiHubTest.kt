package com.mikebever.glassesbridge.core

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AiHubTest {
  @Test
  fun parsesUnifiedFeedAndSortsChatsNewestFirst() {
    val raw =
        """
        {
          "helios_online": true,
          "projects": [
            {"app": "antigravity", "id": "p1", "name": "3D Printing and Hardware", "updated": 200},
            {"app": "claude-code", "id": "", "name": "glasses-bridge", "updated": 150}
          ],
          "chats": [
            {"id": "c-old", "source": "glasses", "app": "claude", "assistant": "claude", "title": "Old", "updated": 100, "can_reply": true},
            {"id": "c-new", "source": "antigravity", "app": "antigravity", "assistant": "antigravity", "title": "Newest", "project": "3D Printing and Hardware", "updated": 300, "can_reply": true}
          ]
        }
        """
            .trimIndent()
    val feed = AiHub.parseFeed(raw)
    assertTrue(feed.heliosOnline)
    assertEquals(2, feed.projects.size)
    assertEquals(listOf("c-new", "c-old"), feed.chats.map { it.id })
    assertEquals("3D Printing and Hardware", feed.chats[0].project)
    assertTrue(feed.chats[0].canReply)
  }

  @Test
  fun parsesChatDetailAndReplies() {
    val detail =
        AiHub.parseDetail(
            """
            {
              "id": "g-1",
              "source": "glasses",
              "app": "claude",
              "assistant": "claude",
              "title": "Resistor check",
              "can_reply": true,
              "messages": [
                {"role": "user", "text": "What is this?", "at": 100, "photo": "g-1_001.jpg"},
                {"role": "assistant", "text": "A 10k resistor.", "at": 101, "assistant": "claude"}
              ]
            }
            """
                .trimIndent())
    assertNotNull(detail)
    assertEquals(2, detail!!.messages.size)
    assertEquals("g-1_001.jpg", detail.messages[0].photo)
    assertNull(AiHub.parseDetail("bad json"))

    val rep = AiHub.parseReply("""{"heard":"hi","answer":"hello","saw_photo":true,"chat_id":"g-1"}""")
    assertEquals("hello", rep.answer)
    assertTrue(rep.sawPhoto)
    assertEquals("g-1", rep.chatId)
  }

  @Test
  fun buildsBodiesAndFormatsAge() {
    val body = JSONObject(AiHub.replyBody(text = "Check this", takePhoto = true, assistant = "claude"))
    assertEquals("Check this", body.getString("text"))
    assertTrue(body.getBoolean("take_photo"))
    assertEquals("claude", body.getString("assistant"))
    assertFalse(body.has("photo_b64"))

    assertEquals("Just now", AiHub.formatAge(1000, 1020))
    assertEquals("5m ago", AiHub.formatAge(1000, 1300))
    assertEquals("2h ago", AiHub.formatAge(1000, 8200))
    assertEquals("Yesterday", AiHub.formatAge(1000, 90000))
    assertEquals("3d ago", AiHub.formatAge(1000, 1000 + 3 * 86400))
    assertEquals("Antigravity", AiHub.appLabel("antigravity"))
    assertEquals("Claude Duet", AiHub.appLabel("claude-duet"))
  }

  @Test
  fun providerPackageIdsMatchPlayStore() {
    assertEquals("com.google.android.apps.antigravity", AiHub.ANTIGRAVITY.pkg)
    assertEquals("com.anthropic.claude", AiHub.CLAUDE.pkg)
    assertEquals("com.anthropic.aibo", AiHub.CLAUDE_DUET.pkg)
    assertEquals("com.google.android.apps.bard", AiHub.GEMINI.pkg)
    assertEquals("com.google.chromeremotedesktop", AiHub.REMOTE_DESKTOP.pkg)
  }
}
