package io.local.glassesbridge

import java.nio.ByteBuffer
import org.json.JSONObject

/** docs/PROTOCOL.md (v1), the /control link. The server makes every decision. */
object Protocol {
    fun envelope(type: String, payload: JSONObject, id: String, ts: Long): String =
        JSONObject().put("v", 1).put("type", type).put("id", id).put("ts", ts)
            .put("payload", payload).toString()

    /** Binary photo frame: [kind=3][flags][pts µs, int64 big-endian][JPEG]. */
    fun photoFrame(jpeg: ByteArray, ptsMicros: Long): ByteArray =
        ByteBuffer.allocate(10 + jpeg.size).put(3).put(0).putLong(ptsMicros).put(jpeg).array()

    /** Accepts "evo-x1.example.ts.net", with or without scheme, port or path. */
    fun controlUrl(host: String): String? {
        // ws:// only works where the build allows cleartext (the emulator test).
        val scheme = if (host.trim().startsWith("ws://")) "ws" else "wss"
        var h = host.trim().substringAfter("://").substringBefore('/')
        if (h.isEmpty() || h.any { it.isWhitespace() || it == '@' }) return null
        if (':' !in h) h = "$h:8796"
        return "$scheme://$h/control"
    }
}
