package com.mikebever.glassesbridge.net

import android.util.Log
import com.mikebever.glassesbridge.core.Backoff
import com.mikebever.glassesbridge.service.LinkStatus
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/** One WebSocket to the server that keeps itself connected (backoff 1 s .. 30 s) until [stop]. */
class WsLink(
    private val name: String,
    private val client: OkHttpClient,
    private val scope: CoroutineScope,
    private val url: () -> String?,
    private val headers: () -> Map<String, String>,
    private val listener: Listener,
) {
  interface Listener {
    fun onOpen() {}

    fun onText(text: String) {}

    fun onBinary(bytes: ByteArray) {}

    fun onDown(reason: String) {}
  }

  private val tag = "GB.Ws.$name"
  private val _status = MutableStateFlow(LinkStatus.OFF)
  val status: StateFlow<LinkStatus> = _status

  @Volatile
  var lastError: String = ""
    private set

  private var ws: WebSocket? = null
  private var generation = 0
  private var wanted = false
  private val backoff = Backoff()
  private var retry: Job? = null

  val up: Boolean
    get() = _status.value == LinkStatus.UP

  @Synchronized
  fun start() {
    if (wanted) return
    wanted = true
    connect()
  }

  @Synchronized
  fun stop() {
    wanted = false
    retry?.cancel()
    retry = null
    generation++
    ws?.close(1000, "bye")
    ws = null
    _status.value = LinkStatus.OFF
  }

  /** The network came back or settings changed: try now instead of waiting out the backoff. */
  @Synchronized
  fun reconnectNow(force: Boolean = false) {
    if (!wanted) return
    backoff.reset()
    if (_status.value == LinkStatus.UP && !force) return
    retry?.cancel()
    generation++
    ws?.cancel()
    ws = null
    connect()
  }

  @Synchronized
  private fun connect() {
    val u = url()
    if (u == null) {
      fail(generation, "No server address. Set it in Setup.")
      return
    }
    val gen = ++generation
    _status.value = LinkStatus.CONNECTING
    val req = Request.Builder().url(u).apply { headers().forEach { (k, v) -> header(k, v) } }.build()
    ws =
        client.newWebSocket(
            req,
            object : WebSocketListener() {
              override fun onOpen(webSocket: WebSocket, response: Response) {
                synchronized(this@WsLink) {
                  if (gen != generation) return
                  backoff.reset()
                  lastError = ""
                  _status.value = LinkStatus.UP
                }
                listener.onOpen()
              }

              override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen == generation) listener.onText(text)
              }

              override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (gen == generation) listener.onBinary(bytes.toByteArray())
              }

              override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
              }

              override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                fail(gen, "The server closed the link.")
              }

              override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                fail(gen, plainWords(t, response))
              }
            })
  }

  private fun fail(gen: Int, reason: String) {
    synchronized(this) {
      if (gen != generation) return
      ws = null
      lastError = reason
      _status.value = if (wanted) LinkStatus.DOWN else LinkStatus.OFF
      if (wanted) {
        retry?.cancel()
        val wait = backoff.next()
        Log.i(tag, "down ($reason); retry in ${wait} ms")
        retry =
            scope.launch {
              delay(wait)
              synchronized(this@WsLink) { if (wanted && ws == null) connect() }
            }
      }
    }
    listener.onDown(reason)
  }

  fun sendText(text: String): Boolean = if (up) ws?.send(text) ?: false else false

  fun sendBinary(bytes: ByteArray): Boolean = if (up) ws?.send(bytes.toByteString()) ?: false else false

  /** Bytes waiting in OkHttp's outgoing queue (to drop video when the link falls behind). */
  fun queued(): Long = ws?.queueSize() ?: 0L

  companion object {
    fun plainWords(t: Throwable, response: Response?): String {
      val code = response?.code
      if (code == 403) return "This phone's Tailscale login isn't allowed on the server."
      if (code != null && code != 101) return "The server answered $code."
      return when (t) {
        is UnknownHostException -> "The server name wasn't found. Is Tailscale on?"
        is ConnectException -> "The server refused the connection. Is it running?"
        is SocketTimeoutException -> "The server didn't answer in time."
        is SSLException -> "The secure connection failed."
        else -> t.message?.takeIf { it.isNotBlank() }?.let { "Connection lost: $it" } ?: "Connection lost."
      }
    }
  }
}
