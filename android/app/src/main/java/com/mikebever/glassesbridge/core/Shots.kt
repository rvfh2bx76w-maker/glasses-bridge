package com.mikebever.glassesbridge.core

/** Which new phone pictures go to List It, decided without Android types so it can be tested. */
object Shots {
  /** Where the phone's camera and screenshot tool save. Anything else (downloads, chat apps) is never sent. */
  fun kind(relativePath: String?): String? {
    val p = (relativePath ?: "").lowercase().trimEnd('/') + "/"
    return when {
      p.contains("screenshots/") -> "screenshot"
      p.startsWith("dcim/camera/") || p.startsWith("dcim/100") || p == "dcim/" -> "photo"
      else -> null
    }
  }

  /** True when a picture should be sent: taken (added) after sending was turned on, and not sent already. */
  fun wanted(addedSec: Long, sinceSec: Long, id: Long, sent: Set<Long>, relativePath: String?): Boolean =
      sinceSec > 0 && addedSec >= sinceSec && id !in sent && kind(relativePath) != null
}
