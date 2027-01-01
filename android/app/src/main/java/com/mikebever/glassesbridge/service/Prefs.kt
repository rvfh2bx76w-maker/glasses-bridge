package com.mikebever.glassesbridge.service

import android.content.Context
import com.mikebever.glassesbridge.core.ServerUrl

/** Settings on this phone. The optional token is never logged or shown again after saving. */
class Prefs(context: Context) {
  private val sp = context.applicationContext.getSharedPreferences("bridge", Context.MODE_PRIVATE)

  var serverUrl: String
    get() = sp.getString("server", null)?.let { ServerUrl.normalize(it) } ?: ServerUrl.DEFAULT
    set(v) = sp.edit().putString("server", v).apply()

  var token: String
    get() = sp.getString("token", "") ?: ""
    set(v) = sp.edit().putString("token", v.trim()).apply()

  /** Voice commands and glasses buttons while the app is idle. */
  var handsFree: Boolean
    get() = sp.getBoolean("handsFree", true)
    set(v) = sp.edit().putBoolean("handsFree", v).apply()

  /** Listen for the wake word on the phone's own mic (audio stays on the phone until it's heard). */
  var wakeWord: Boolean
    get() = sp.getBoolean("wakeWord", true)
    set(v) = sp.edit().putBoolean("wakeWord", v).apply()

  /** Started by Mike and not stopped: start again after the phone restarts. */
  var runAtBoot: Boolean
    get() = sp.getBoolean("runAtBoot", false)
    set(v) = sp.edit().putBoolean("runAtBoot", v).apply()

  fun asked(permission: String): Boolean = sp.getBoolean("asked:$permission", false)

  fun markAsked(permission: String) = sp.edit().putBoolean("asked:$permission", true).apply()

  fun authHeaders(): Map<String, String> = token.takeIf { it.isNotEmpty() }?.let { mapOf("Authorization" to "Bearer $it") } ?: emptyMap()
}
