package com.mikebever.glassesbridge.core

import java.util.UUID
import org.json.JSONObject

/** Text envelope on /glasses and /control: `{v, type, id, ts, payload}`. */
object Envelope {
  fun build(
      type: String,
      payload: JSONObject = JSONObject(),
      id: String = UUID.randomUUID().toString(),
      ts: Long = System.currentTimeMillis(),
  ): String =
      JSONObject()
          .put("v", 1)
          .put("type", type)
          .put("id", id)
          .put("ts", ts)
          .put("payload", payload)
          .toString()

  data class Parsed(val type: String, val payload: JSONObject)

  fun parse(text: String): Parsed? {
    val o =
        try {
          JSONObject(text)
        } catch (_: Exception) {
          return null
        }
    val type = o.optString("type", "")
    if (type.isEmpty()) return null
    return Parsed(type, o.optJSONObject("payload") ?: JSONObject())
  }
}
