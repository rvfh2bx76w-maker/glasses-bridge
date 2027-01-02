package com.mikebever.glassesbridge.core

import org.json.JSONObject

/** A native subscription AI app tile on the AI screen. */
data class AiProviderApp(
    val id: String,
    val label: String,
    val pkg: String,
    val subtitle: String,
)

/** One project returned by GET /ai/chats (Helios Antigravity, hooks, or saved chats). */
data class AiProject(
    val app: String,
    val id: String,
    val name: String,
    val updated: Long,
)

/** One chat row in the unified recent-chats feed across all apps. */
data class AiChatSummary(
    val id: String,
    val source: String,
    val app: String,
    val assistant: String,
    val title: String,
    val project: String,
    val projectId: String,
    val updated: Long,
    val preview: String,
    val messageCount: Int,
    val canReply: Boolean,
)

/** One message inside an opened chat (GET /ai/chats/<source>/<id>). */
data class AiChatMessage(
    val role: String,
    val text: String,
    val at: Long,
    val assistant: String = "",
    val model: String = "",
    val photo: String = "",
)

/** Full detail of an opened chat. */
data class AiChatDetail(
    val id: String,
    val source: String,
    val app: String,
    val assistant: String,
    val title: String,
    val project: String,
    val canReply: Boolean,
    val messages: List<AiChatMessage>,
)

/** Parsed GET /ai/chats payload. */
data class AiFeed(
    val heliosOnline: Boolean = false,
    val projects: List<AiProject> = emptyList(),
    val chats: List<AiChatSummary> = emptyList(),
)

/** Parsed POST /ai/chats/<source>/<id>/reply payload. */
data class AiReplyResult(
    val heard: String = "",
    val answer: String = "",
    val error: String = "",
    val sawPhoto: Boolean = false,
    val chatId: String = "",
)

object AiHub {
  val ANTIGRAVITY = AiProviderApp("antigravity", "Antigravity", "com.google.android.apps.antigravity", "Projects & agents")
  val GEMINI = AiProviderApp("gemini", "Gemini", "com.google.android.apps.bard", "Google AI app")
  val CLAUDE = AiProviderApp("claude", "Claude", "com.anthropic.claude", "Chat & voice")
  val CLAUDE_DUET = AiProviderApp("claude-duet", "Claude Duet", "com.anthropic.aibo", "Background agent")
  val REMOTE_DESKTOP = AiProviderApp("remote-desktop", "Remote Desktop", "com.google.chromeremotedesktop", "Helios screen")

  fun parseFeed(text: String): AiFeed {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return AiFeed()
        }
    val projects = ArrayList<AiProject>()
    o.optJSONArray("projects")?.let { arr ->
      for (i in 0 until arr.length()) {
        val p = arr.optJSONObject(i) ?: continue
        val name = p.optString("name", "").trim()
        if (name.isEmpty()) continue
        projects +=
            AiProject(
                app = p.optString("app", ""),
                id = p.optString("id", ""),
                name = name,
                updated = p.optLong("updated", 0L),
            )
      }
    }
    val chats = ArrayList<AiChatSummary>()
    o.optJSONArray("chats")?.let { arr ->
      for (i in 0 until arr.length()) {
        val c = arr.optJSONObject(i) ?: continue
        val id = c.optString("id", "").trim()
        if (id.isEmpty()) continue
        chats +=
            AiChatSummary(
                id = id,
                source = c.optString("source", "glasses"),
                app = c.optString("app", "glasses"),
                assistant = c.optString("assistant", ""),
                title = c.optString("title", "Untitled chat").ifBlank { "Untitled chat" },
                project = c.optString("project", ""),
                projectId = c.optString("project_id", ""),
                updated = c.optLong("updated", 0L),
                preview = c.optString("preview", ""),
                messageCount = c.optInt("message_count", 0),
                canReply = c.optBoolean("can_reply", false),
            )
      }
    }
    chats.sortByDescending { it.updated }
    return AiFeed(
        heliosOnline = o.optBoolean("helios_online", false),
        projects = projects,
        chats = chats,
    )
  }

  fun parseDetail(text: String): AiChatDetail? {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return null
        }
    val id = o.optString("id", "").trim()
    if (id.isEmpty()) return null
    val msgs = ArrayList<AiChatMessage>()
    o.optJSONArray("messages")?.let { arr ->
      for (i in 0 until arr.length()) {
        val m = arr.optJSONObject(i) ?: continue
        msgs +=
            AiChatMessage(
                role = m.optString("role", "assistant"),
                text = m.optString("text", ""),
                at = m.optLong("at", 0L),
                assistant = m.optString("assistant", ""),
                model = m.optString("model", ""),
                photo = m.optString("photo", ""),
            )
      }
    }
    return AiChatDetail(
        id = id,
        source = o.optString("source", "glasses"),
        app = o.optString("app", "glasses"),
        assistant = o.optString("assistant", ""),
        title = o.optString("title", "Chat").ifBlank { "Chat" },
        project = o.optString("project", ""),
        canReply = o.optBoolean("can_reply", true),
        messages = msgs,
    )
  }

  fun parseReply(text: String): AiReplyResult {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return AiReplyResult(error = "EVO-X1 sent an answer I couldn't read.")
        }
    val ans = o.optString("answer", "").ifBlank { o.optString("reply", "") }
    return AiReplyResult(
        heard = o.optString("heard", ""),
        answer = ans,
        error = o.optString("error", ""),
        sawPhoto = o.optBoolean("saw_photo", false),
        chatId = o.optString("chat_id", "").ifBlank { o.optString("conversation_id", "") },
    )
  }

  fun createBody(assistant: String, project: String = "", title: String = ""): String {
    val o = JSONObject().put("assistant", assistant)
    if (project.isNotBlank()) o.put("project", project)
    if (title.isNotBlank()) o.put("title", title)
    return o.toString()
  }

  fun replyBody(
      text: String? = null,
      wav: ByteArray? = null,
      jpeg: ByteArray? = null,
      takePhoto: Boolean = false,
      assistant: String? = null,
  ): String {
    val o = JSONObject()
    if (!text.isNullOrBlank()) o.put("text", text)
    if (wav != null) o.put("audio_wav_b64", java.util.Base64.getEncoder().encodeToString(wav))
    if (jpeg != null) o.put("photo_b64", java.util.Base64.getEncoder().encodeToString(jpeg))
    if (takePhoto) o.put("take_photo", true)
    if (!assistant.isNullOrBlank()) o.put("assistant", assistant)
    return o.toString()
  }

  fun appLabel(app: String): String =
      when (app.lowercase()) {
        "antigravity" -> "Antigravity"
        "claude" -> "Claude"
        "claude-code" -> "Claude Code"
        "claude-duet" -> "Claude Duet"
        "gemini" -> "Gemini"
        "gemini-live" -> "Gemini Live"
        "gpt" -> "GPT"
        "grok" -> "Grok"
        "deepseek" -> "DeepSeek"
        "local" -> "Local"
        else -> app.replaceFirstChar { it.uppercase() }.ifBlank { "AI" }
      }

  fun formatAge(epochSec: Long, nowSec: Long): String {
    if (epochSec <= 0L) return ""
    val diff = (nowSec - epochSec).coerceAtLeast(0L)
    return when {
      diff < 60L -> "Just now"
      diff < 3600L -> "${diff / 60L}m ago"
      diff < 86400L -> "${diff / 3600L}h ago"
      diff < 172800L -> "Yesterday"
      else -> "${diff / 86400L}d ago"
    }
  }
}
