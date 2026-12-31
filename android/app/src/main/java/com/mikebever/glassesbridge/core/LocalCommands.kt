package com.mikebever.glassesbridge.core

/** The few phrases the phone acts on itself, before anything goes to the server. */
enum class LocalCommand {
  GO_LIVE,
  STOP_LIVE,
}

object LocalCommands {
  private val goLive = Regex("""\b(go|start|turn on|begin) live\b|\blive mode\b|\bgo life\b""")
  private val stopLive = Regex("""\b(stop|end|exit|quit|turn off|close|cancel) (the )?live\b|\bstop life\b""")

  fun normalize(text: String): String =
      text.lowercase().replace(Regex("[^a-z0-9' ]"), " ").replace(Regex("\\s+"), " ").trim()

  /** Only short utterances count, so a sentence that merely mentions "live" doesn't trigger anything. */
  fun match(text: String, maxWords: Int = 6): LocalCommand? {
    val t = normalize(text)
    if (t.isEmpty() || t.split(' ').size > maxWords) return null
    return when {
      stopLive.containsMatchIn(t) -> LocalCommand.STOP_LIVE
      goLive.containsMatchIn(t) -> LocalCommand.GO_LIVE
      else -> null
    }
  }

  /** "stop live" said to Gemini: checked in the tail of what Gemini heard, any length. */
  fun endsWithStopLive(text: String): Boolean {
    val words = normalize(text).split(' ')
    val tail = words.takeLast(4).joinToString(" ")
    return stopLive.containsMatchIn(tail)
  }
}
