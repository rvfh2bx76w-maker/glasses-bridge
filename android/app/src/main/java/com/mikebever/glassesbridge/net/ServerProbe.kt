package com.mikebever.glassesbridge.net

import com.mikebever.glassesbridge.core.ServerReach
import com.mikebever.glassesbridge.core.ServerUrl
import com.mikebever.glassesbridge.service.Bridge
import com.mikebever.glassesbridge.service.Prefs
import com.mikebever.glassesbridge.service.ServerUi
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject

/** GET /health: is EVO-X1 reachable over Tailscale, and does it let this phone in? */
object ServerProbe {
  private val client =
      OkHttpClient.Builder()
          .connectTimeout(6, TimeUnit.SECONDS)
          .readTimeout(6, TimeUnit.SECONDS)
          .callTimeout(10, TimeUnit.SECONDS)
          .build()

  suspend fun check(prefs: Prefs): ServerUi {
    Bridge.update { it.copy(server = it.server.copy(reach = ServerReach.CHECKING)) }
    val result =
        withContext(Dispatchers.IO) {
          val url = ServerUrl.https(prefs.serverUrl, "/health")
          try {
            val req = Request.Builder().url(url).apply { prefs.authHeaders().forEach { (k, v) -> header(k, v) } }.build()
            client.newCall(req).execute().use { r ->
              val body = r.body?.string().orEmpty()
              val o = try { JSONObject(body) } catch (_: Exception) { null }
              when {
                o == null || o.optString("service") != "glasses-bridge" ->
                    ServerUi(ServerReach.WRONG_SERVICE, "HTTP ${r.code}")
                !o.optBoolean("allowed", false) -> ServerUi(ServerReach.NOT_ALLOWED, "", o.optString("version"))
                else -> ServerUi(ServerReach.OK, "", o.optString("version"))
              }
            }
          } catch (e: Exception) {
            ServerUi(ServerReach.UNREACHABLE, WsLink.plainWords(e, null))
          }
        }
    Bridge.update { it.copy(server = result) }
    return result
  }
}
