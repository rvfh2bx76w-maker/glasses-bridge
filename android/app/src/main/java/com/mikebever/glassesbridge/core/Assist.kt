package com.mikebever.glassesbridge.core

import org.json.JSONObject

/** One AI Mike can have answer (server/assistant.py, models.json "assistants"). */
data class AiChoice(val name: String, val say: String)

/** The server's answer to one spoken turn (POST /assistant/turn). */
data class AssistReply(
    val heard: String = "",
    val answer: String = "",
    val error: String = "",
    val who: String = "",
    val say: String = "",
    val needPhoto: Boolean = false,
    val switched: Boolean = false,
)

object Assist {
  fun parseReply(text: String): AssistReply {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return AssistReply(error = "EVO-X1 sent an answer I couldn't read.")
        }
    return AssistReply(
        heard = o.optString("heard", ""),
        answer = o.optString("answer", ""),
        error = o.optString("error", ""),
        who = o.optString("assistant", ""),
        say = o.optString("say", ""),
        needPhoto = o.optBoolean("need_photo", false),
        switched = o.optBoolean("switched", false),
    )
  }

  /** GET /assistant.json -> (current name, choices). */
  fun parseChoices(text: String): Pair<String, List<AiChoice>> {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return "" to emptyList()
        }
    val arr = o.optJSONArray("choices")
    val list = ArrayList<AiChoice>()
    if (arr != null) {
      for (i in 0 until arr.length()) {
        val c = arr.optJSONObject(i) ?: continue
        val n = c.optString("name", "")
        if (n.isNotEmpty()) list += AiChoice(n, c.optString("say", n))
      }
    }
    return o.optString("current", "") to list
  }

  /** Body for POST /assistant/turn. */
  fun turnBody(text: String? = null, wav: ByteArray? = null, jpeg: ByteArray? = null): String {
    val o = JSONObject()
    if (!text.isNullOrBlank()) o.put("text", text)
    if (wav != null) o.put("audio_wav_b64", java.util.Base64.getEncoder().encodeToString(wav))
    if (jpeg != null) o.put("photo_b64", java.util.Base64.getEncoder().encodeToString(jpeg))
    return o.toString()
  }

  private val verbs = listOf("ask", "use", "switch to", "talk to", "change to")

  /**
   * True when something heard through the glasses is meant for an AI by name: "ask Claude ...",
   * "use GPT", "Grok, ...". Those go to the assistant instead of the conductor.
   */
  fun addressed(text: String, choices: List<AiChoice>): Boolean {
    val t = LocalCommands.normalize(text).removePrefix("hey ").removePrefix("ok ").removePrefix("okay ")
    if (t.isEmpty()) return false
    val names = choices.flatMap { listOf(it.name.lowercase(), LocalCommands.normalize(it.say)) }.filter { it.isNotEmpty() }
    for (n in names) {
      for (v in verbs) if (t == "$v $n" || t.startsWith("$v $n ") || t.startsWith("$v the $n")) return true
      if (text.trim().lowercase().startsWith("$n,")) return true
    }
    return false
  }
}
