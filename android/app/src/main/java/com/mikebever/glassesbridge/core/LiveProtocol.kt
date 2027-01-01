package com.mikebever.glassesbridge.core

import org.json.JSONObject

/** The `/live` socket (server/gemini_live.py): Gemini Live relayed by EVO-X1. */
sealed class LiveEvent {
  data class Ready(val model: String, val voice: String) : LiveEvent()

  data class Transcript(val role: String, val text: String) : LiveEvent()

  data object Interrupted : LiveEvent()

  data object TurnComplete : LiveEvent()

  data class Tool(val name: String, val status: String, val summary: String) : LiveEvent()

  data class Error(val message: String) : LiveEvent()

  data class GoAway(val detail: String) : LiveEvent()

  data object Stopped : LiveEvent()

  /** EVO-X1 reconnected to Gemini and the conversation carried on (server 0.6.3+). */
  data object Resumed : LiveEvent()

  data class Unknown(val type: String) : LiveEvent()
}

object LiveProtocol {
  const val MIC: Byte = 0x01
  const val FRAME: Byte = 0x02
  const val VOICE: Byte = 0x03

  /** PCM16 mono little-endian rates. */
  const val MIC_RATE = 16_000
  const val VOICE_RATE = 24_000

  fun startMessage(): String = JSONObject().put("type", "start").toString()

  fun stopMessage(): String = JSONObject().put("type", "stop").toString()

  fun textMessage(text: String): String = JSONObject().put("type", "text").put("text", text).toString()

  fun mic(pcm: ByteArray, offset: Int = 0, length: Int = pcm.size): ByteArray = tagged(MIC, pcm, offset, length)

  fun frame(jpeg: ByteArray): ByteArray = tagged(FRAME, jpeg, 0, jpeg.size)

  /** Gemini's voice from a binary message, or null when it isn't one. */
  fun voice(message: ByteArray): ByteArray? =
      if (message.size > 1 && message[0] == VOICE) message.copyOfRange(1, message.size) else null

  fun parse(text: String): LiveEvent? {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return null
        }
    return when (val t = o.optString("type", "")) {
      "ready" -> LiveEvent.Ready(o.optString("model", ""), o.optString("voice", ""))
      "transcript" -> LiveEvent.Transcript(o.optString("role", "model"), o.optString("text", ""))
      "interrupted" -> LiveEvent.Interrupted
      "turn_complete" -> LiveEvent.TurnComplete
      "tool" -> LiveEvent.Tool(o.optString("name", ""), o.optString("status", ""), o.optString("summary", ""))
      "error" -> LiveEvent.Error(o.optString("message", "Something went wrong."))
      "go_away" -> LiveEvent.GoAway(o.opt("detail")?.toString() ?: "")
      "stopped" -> LiveEvent.Stopped
      "resumed" -> LiveEvent.Resumed
      "" -> null
      else -> LiveEvent.Unknown(t)
    }
  }

  private fun tagged(tag: Byte, data: ByteArray, offset: Int, length: Int): ByteArray {
    val out = ByteArray(length + 1)
    out[0] = tag
    System.arraycopy(data, offset, out, 1, length)
    return out
  }
}

/** One line of the running Live transcript. Gemini sends words in pieces; this joins them. */
data class TranscriptLine(val role: String, val text: String, val done: Boolean = false)

class TranscriptLog(private val max: Int = 60) {
  private val lines = ArrayList<TranscriptLine>()

  val all: List<TranscriptLine>
    get() = lines.toList()

  fun add(role: String, piece: String): List<TranscriptLine> {
    if (piece.isEmpty()) return all
    val last = lines.lastOrNull()
    if (last != null && last.role == role && !last.done) {
      lines[lines.size - 1] = last.copy(text = join(last.text, piece))
    } else {
      lines.add(TranscriptLine(role, piece.trim()))
    }
    trim()
    return all
  }

  /** A tool call, shown as its own finished line. */
  fun note(text: String): List<TranscriptLine> {
    closeOpen()
    lines.add(TranscriptLine("tool", text, done = true))
    trim()
    return all
  }

  fun closeOpen(): List<TranscriptLine> {
    for (i in lines.indices) if (!lines[i].done) lines[i] = lines[i].copy(done = true)
    return all
  }

  /** Words of the newest line by [role] that is still open, or "" if none. */
  fun openText(role: String): String = lines.lastOrNull { it.role == role && !it.done }?.text ?: ""

  fun clear() = lines.clear()

  private fun trim() {
    while (lines.size > max) lines.removeAt(0)
  }

  private fun join(a: String, b: String): String {
    if (a.isEmpty()) return b.trim()
    // Gemini's pieces usually carry their own leading space; add one only when two words would touch.
    return if (b.startsWith(" ") || a.endsWith(" ") || b.firstOrNull()?.let { it in ".,!?;:'’)" } == true) {
      (a + b).replace(Regex(" {2,}"), " ")
    } else {
      "$a $b"
    }
  }
}
