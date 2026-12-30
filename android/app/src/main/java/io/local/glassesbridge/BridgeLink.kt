package io.local.glassesbridge

import android.os.Handler
import android.os.Looper
import java.util.UUID
import java.util.concurrent.TimeUnit
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject

/** The WebSocket to the existing bridge. Reconnects until closed. Callbacks run on the main thread. */
class BridgeLink(
    private val url: String,
    private val onUp: () -> Unit,
    private val onDown: (String) -> Unit,
    private val onMessage: (String, JSONObject) -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder().pingInterval(20, TimeUnit.SECONDS).build()
    private var socket: WebSocket? = null
    private var closed = false
    private var up = false
    private var backoffMs = 1000L

    // The server drops a phone that sends nothing for 45 s.
    private val ping = object : Runnable {
        override fun run() {
            send("ping", JSONObject())
            main.postDelayed(this, 15_000)
        }
    }

    fun start() {
        if (closed) return
        socket = client.newWebSocket(Request.Builder().url(url).build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) = post(webSocket) {
                up = true
                backoffMs = 1000
                main.removeCallbacks(ping)
                main.postDelayed(ping, 15_000)
                onUp()
            }

            override fun onMessage(webSocket: WebSocket, text: String) = post(webSocket) {
                val msg = runCatching { JSONObject(text) }.getOrNull() ?: return@post
                onMessage(msg.optString("type"), msg.optJSONObject("payload") ?: JSONObject())
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) =
                post(webSocket) { lost("closed") }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = post(webSocket) {
                lost(if (response?.code == 403) "this Tailscale login isn't allowed" else "can't reach it")
            }
        })
    }

    private fun post(from: WebSocket, block: () -> Unit) {
        main.post { if (!closed && from === socket) block() }
    }

    private fun lost(why: String) {
        up = false
        main.removeCallbacks(ping)
        onDown(why)
        main.postDelayed({ start() }, backoffMs)
        backoffMs = (backoffMs * 2).coerceAtMost(30_000)
    }

    fun send(type: String, payload: JSONObject): Boolean =
        up && socket?.send(Protocol.envelope(type, payload, UUID.randomUUID().toString(), System.currentTimeMillis())) == true

    fun sendPhoto(jpeg: ByteArray): Boolean =
        up && socket?.send(Protocol.photoFrame(jpeg, System.currentTimeMillis() * 1000).toByteString()) == true

    fun close() {
        closed = true
        up = false
        main.removeCallbacksAndMessages(null)
        socket?.close(1000, null)
    }
}
