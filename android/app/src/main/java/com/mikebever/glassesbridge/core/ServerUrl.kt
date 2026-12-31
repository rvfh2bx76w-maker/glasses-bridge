package com.mikebever.glassesbridge.core

/** The server address the user typed, made into socket and HTTPS addresses. */
object ServerUrl {
  const val DEFAULT = "wss://evo-x1.taild0def2.ts.net:8796"

  /**
   * Accepts `wss://host:port`, `https://host:port`, `host:port` or `host` (port 8796 by default) and
   * returns `wss://host:port`, or null when it isn't an address.
   */
  fun normalize(input: String): String? {
    var s = input.trim()
    if (s.isEmpty()) return null
    var secure = true
    val lower = s.lowercase()
    when {
      lower.startsWith("wss://") -> s = s.substring(6)
      lower.startsWith("https://") -> s = s.substring(8)
      lower.startsWith("ws://") -> {
        s = s.substring(5)
        secure = false
      }
      lower.startsWith("http://") -> {
        s = s.substring(7)
        secure = false
      }
      lower.contains("://") -> return null
    }
    s = s.substringBefore('/').substringBefore('?').substringBefore('#')
    if (s.isEmpty() || s.any { it.isWhitespace() } || s.contains('@')) return null
    val host: String
    val port: Int
    if (s.startsWith("[")) {
      val close = s.indexOf(']')
      if (close < 0) return null
      host = s.substring(0, close + 1)
      val rest = s.substring(close + 1)
      port = if (rest.startsWith(":")) rest.substring(1).toIntOrNull() ?: return null else 8796
    } else {
      val parts = s.split(':')
      if (parts.size > 2) return null
      host = parts[0]
      port = if (parts.size == 2) parts[1].toIntOrNull() ?: return null else 8796
    }
    if (host.isEmpty() || port !in 1..65535) return null
    if (!host.startsWith("[") && !host.all { it.isLetterOrDigit() || it == '.' || it == '-' }) return null
    return (if (secure) "wss://" else "ws://") + host + ":" + port
  }

  fun socket(base: String, path: String): String = base.trimEnd('/') + path

  fun https(base: String, path: String): String =
      base.trimEnd('/').replaceFirst("wss://", "https://").replaceFirst("ws://", "http://") + path

  fun host(base: String): String = base.substringAfter("://").substringBeforeLast(':')
}
