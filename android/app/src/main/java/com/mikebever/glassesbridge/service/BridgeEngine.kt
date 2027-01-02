package com.mikebever.glassesbridge.service

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.wifi.WifiManager
import android.os.Build
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.meta.wearable.dat.camera.types.VideoFrame
import com.meta.wearable.dat.inputs.types.CapturePressType
import com.meta.wearable.dat.inputs.types.InputEvent
import com.mikebever.glassesbridge.BuildConfig
import com.mikebever.glassesbridge.GlassesBridgeApp
import com.mikebever.glassesbridge.MainActivity
import com.mikebever.glassesbridge.R
import com.mikebever.glassesbridge.audio.LiveAudio
import com.mikebever.glassesbridge.audio.Speaker
import com.mikebever.glassesbridge.capture.ShotSync
import com.mikebever.glassesbridge.core.AiChatDetail
import com.mikebever.glassesbridge.core.AiChoice
import com.mikebever.glassesbridge.core.AiHub
import com.mikebever.glassesbridge.core.Assist
import com.mikebever.glassesbridge.core.AssistReply
import com.mikebever.glassesbridge.core.Wav
import com.mikebever.glassesbridge.wake.TfliteNets
import com.mikebever.glassesbridge.wake.WakeWordListener
import java.io.File
import java.security.MessageDigest
import com.mikebever.glassesbridge.core.Envelope
import com.mikebever.glassesbridge.core.HevcPacker
import com.mikebever.glassesbridge.core.LiveEvent
import com.mikebever.glassesbridge.core.LiveProtocol
import com.mikebever.glassesbridge.core.LocalCommand
import com.mikebever.glassesbridge.core.LocalCommands
import com.mikebever.glassesbridge.core.MediaFrame
import com.mikebever.glassesbridge.core.ServerReach
import com.mikebever.glassesbridge.core.ServerUrl
import com.mikebever.glassesbridge.core.TranscriptLog
import com.mikebever.glassesbridge.glasses.Dat
import com.mikebever.glassesbridge.glasses.GlassesController
import com.mikebever.glassesbridge.net.ServerProbe
import com.mikebever.glassesbridge.net.WsLink
import com.mikebever.glassesbridge.video.LiveFrameGrabber
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject

/**
 * Everything the service runs: the glasses, the two server links (/control, /glasses), Live
 * (/live) and the phone's voice. The screens only send it actions and read [Bridge].
 */
class BridgeEngine(private val ctx: Context, private val scope: CoroutineScope) : GlassesController.Listener {
  private val tag = "GB.Engine"
  val prefs = Prefs(ctx)
  private val speaker = Speaker(ctx)
  private val glasses = GlassesController(scope, this)

  private val client =
      OkHttpClient.Builder()
          .connectTimeout(10, TimeUnit.SECONDS)
          .readTimeout(0, TimeUnit.SECONDS)
          .pingInterval(15, TimeUnit.SECONDS)
          .build()

  private val control =
      WsLink("control", client, scope, { ServerUrl.socket(prefs.serverUrl, "/control") }, prefs::authHeaders, ControlListener())
  private val media =
      WsLink("glasses", client, scope, { ServerUrl.socket(prefs.serverUrl, "/glasses") }, prefs::authHeaders, MediaListener())

  private var started = false
  private var listenMode = "off"
  private var speechSeq = 1
  private var helloJob: Job? = null

  // video to the server
  private val packer = HevcPacker()
  private val keyframeSent = MutableStateFlow(false)
  private var frames = 0
  private var bytes = 0L
  private var statsJob: Job? = null

  // Read screen
  private var readJob: Job? = null
  private var screenResult: CompletableDeferred<JSONObject>? = null

  // Live
  @Volatile private var liveWanted = false
  @Volatile private var liveReady = false
  private var live: WsLink? = null
  private var liveAudio: LiveAudio? = null
  private var grabber: LiveFrameGrabber? = null
  private val transcript = TranscriptLog()
  private var liveRestarts = ArrayList<Long>()
  private var conductorSeqOpen = false

  private data class ActiveVoiceChat(val source: String, val id: String, val assistant: String, val title: String)

  @Volatile private var activeVoiceChat: ActiveVoiceChat? = null
  private var aiReplyJob: Job? = null

  private var wakeLock: PowerManager.WakeLock? = null
  private var wifiLock: WifiManager.WifiLock? = null
  private var netCallback: ConnectivityManager.NetworkCallback? = null

  // ------------------------------------------------------------------ lifecycle

  fun start() {
    if (started) return
    started = true
    Bridge.update { it.copy(running = true) }
    Dat.init(ctx)
    glasses.setHandsFree(prefs.handsFree)
    glasses.start()
    control.start()
    media.start()
    scope.launch { control.status.collect { s -> Bridge.update { it.copy(control = s, linkDetail = control.lastError) } } }
    scope.launch { media.status.collect { s -> Bridge.update { it.copy(media = s) } } }
    scope.launch { refresh() }
    scope.launch {
      // While the server is down, re-check /health every 30 s so Setup says why.
      while (isActive) {
        delay(30_000)
        if (!control.up) ServerProbe.check(prefs)
      }
    }
    scope.launch {
      while (isActive) {
        delay(1_000)
        // Keep the CPU (and so the server link's pings) awake while anything is going on: video,
        // Live, or a module that is waiting on an answer. Otherwise EVO-X1 drops the link after 45 s.
        holdLocks(glasses.videoWanted || liveWanted || listenMode != "off" ||
            activeVoiceChat != null || Bridge.state.value.module.phase != "idle")
        if (liveWanted) Bridge.update { it.copy(live = it.live.copy(speaking = liveAudio?.playing == true)) }
      }
    }
    watchNetwork()
    scope.launch { Bridge.state.map { it.glasses.session == "started" }.distinctUntilChanged().collect { updateWake() } }
    shots.start()
    showShots()
    scope.launch {
      // Who answers, and the wake-word models: fetched from EVO-X1 once it answers, then kept up.
      while (isActive) {
        if (control.up) {
          withContext(Dispatchers.IO) { refreshAssist() }
          updateWake()
          delay(if (wakeNets != null || !prefs.wakeWord) 10 * 60_000L else 60_000L)
        } else {
          delay(5_000)
        }
      }
    }
  }

  fun shutdown() {
    if (!started) return
    started = false
    stopLive(say = false, now = true)
    stopWake()
    shots.stop()
    readJob?.cancel()
    glasses.stop()
    control.stop()
    media.stop()
    speaker.shutdown()
    holdLocks(false)
    netCallback?.let { ctx.getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) }
    netCallback = null
    Bridge.update {
      it.copy(running = false, control = LinkStatus.OFF, media = LinkStatus.OFF, live = LiveUi(), read = ReadUi())
    }
  }

  /** Re-check what Setup shows: glasses permissions and the server. */
  suspend fun refresh() {
    Dat.init(ctx)
    Dat.refreshPermissions()
    ServerProbe.check(prefs)
  }

  fun settingsChanged() {
    glasses.setHandsFree(prefs.handsFree)
    control.reconnectNow(force = true)
    media.reconnectNow(force = true)
    scope.launch { ServerProbe.check(prefs) }
  }

  private fun watchNetwork() {
    val cm = ctx.getSystemService(ConnectivityManager::class.java)
    val cb =
        object : ConnectivityManager.NetworkCallback() {
          override fun onAvailable(network: Network) {
            control.reconnectNow()
            media.reconnectNow()
            live?.reconnectNow()
          }
        }
    try {
      cm.registerDefaultNetworkCallback(cb)
      netCallback = cb
    } catch (e: Exception) {
      Log.w(tag, "network callback: $e")
    }
  }

  private fun holdLocks(on: Boolean) {
    if (on) {
      if (wakeLock?.isHeld != true) {
        wakeLock =
            ctx.getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "GlassesBridge:stream")
                .apply {
                  setReferenceCounted(false)
                  acquire(4 * 60 * 60 * 1000L)
                }
      }
      if (liveWanted && wifiLock == null) {
        wifiLock =
            ctx.applicationContext
                .getSystemService(WifiManager::class.java)
                ?.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "GlassesBridge:live")
                ?.apply {
              setReferenceCounted(false)
              acquire()
            }
      }
    } else {
      wakeLock?.let { if (it.isHeld) it.release() }
      wakeLock = null
    }
    if ((!on || !liveWanted) && wifiLock != null) {
      wifiLock?.let { if (it.isHeld) it.release() }
      wifiLock = null
    }
  }

  // ------------------------------------------------------------------ actions from the screens

  fun onAction(action: String, arg: String?) {
    when (action) {
      ACTION_LIVE_TOGGLE -> if (liveWanted) stopLive() else startLive()
      ACTION_LIVE_START -> startLive()
      ACTION_LIVE_STOP -> stopLive()
      ACTION_READ_SCREEN -> readScreen()
      ACTION_MODULE -> arg?.let { startModule(it) }
      ACTION_CMD -> arg?.let { sendCmd(it) }
      ACTION_REFRESH -> scope.launch { refresh() }
      ACTION_SETTINGS -> settingsChanged()
      ACTION_RESTART_GLASSES -> glasses.restartSession()
      ACTION_AI_REFRESH -> scope.launch(Dispatchers.IO) { refreshAiFeed() }
      ACTION_AI_OPEN -> arg?.let { openAiChatArg(it) }
      ACTION_AI_CLOSE -> Bridge.update { it.copy(aiHub = it.aiHub.copy(openChat = null, openLoading = false, error = "")) }
      ACTION_AI_NEW -> arg?.let { createAiChatArg(it) }
      ACTION_AI_REPLY -> arg?.let { replyAiChatArg(it) }
      ACTION_AI_TALK -> arg?.let { startAiTalkArg(it) }
      ACTION_AI_TALK_STOP -> stopActiveVoiceChat(speak = false)
    }
  }

  private fun problem(message: String, speak: Boolean = false, short: String = message) {
    Bridge.error(message)
    if (speak) speaker.say(short, interrupt = false)
  }

  // ------------------------------------------------------------------ /control

  private inner class ControlListener : WsLink.Listener {
    override fun onOpen() {
      sendHello()
      scope.launch { ServerProbe.check(prefs) }
    }

    override fun onText(text: String) {
      val e = Envelope.parse(text) ?: return
      scope.launch { onControl(e.type, e.payload) }
    }

    override fun onDown(reason: String) {
      listenMode = "off"
      Bridge.update { it.copy(listen = "off") }
    }
  }

  private fun controlHello(): JSONObject =
      JSONObject()
          .put("app", "GlassesBridge-Android")
          .put("version", BuildConfig.VERSION_NAME)
          .put("platform", "android")
          .put(
              "capabilities",
              JSONObject()
                  .put("inputs", glasses.inputsAvailable)
                  .put("speech", if (glasses.speechAvailable) "glasses" else "none")
                  .put("voice_invocation", false)
                  .put("tts", true)
                  .put("standby", glasses.inputsAvailable || glasses.speechAvailable))
          .put("features", JSONArray(listOf("jobs", "welcome", "say")))

  private fun sendHello() {
    control.sendText(Envelope.build("hello", controlHello()))
  }

  override fun onCapabilitiesChanged() {
    helloJob?.cancel()
    helloJob =
        scope.launch {
          delay(300)
          sendHello()
        }
  }

  private fun onControl(type: String, p: JSONObject) {
    when (type) {
      "welcome" -> {
        val mods = LinkedHashMap<String, String>()
        val arr = p.optJSONArray("modules") ?: JSONArray()
        for (i in 0 until arr.length()) {
          val m = arr.optJSONObject(i) ?: continue
          mods[m.optString("id")] = m.optString("title", m.optString("id"))
        }
        Bridge.update { it.copy(modules = mods, server = it.server.copy(version = p.optString("server_version", it.server.version))) }
      }
      "say" -> {
        val text = p.optString("text")
        speaker.say(text, p.optBoolean("interrupt", true))
        Bridge.update { st -> st.copy(module = st.module.copy(said = (st.module.said + text).takeLast(6))) }
      }
      "chime" -> speaker.chime(p.optString("name", "ok"))
      "listen" -> {
        listenMode = p.optString("mode", "off")
        Bridge.update { it.copy(listen = listenMode) }
      }
      "capture" -> if (p.optString("action") == "photo") scope.launch { takePhotoForServer() }
      "stream" -> if (p.optBoolean("on")) glasses.holdVideo("server", 120_000) else glasses.releaseVideo("server")
      "state" -> Bridge.update { st -> st.copy(module = moduleFrom(p, st.module)) }
      "job" -> Unit // the state message carries what the screen shows
      "notify" -> notifyUser(p.optString("title", "Glasses Bridge"), p.optString("body"), p.optBoolean("only_if_background", true))
      "pong" -> Unit
      else -> Log.i(tag, "control: unhandled $type")
    }
  }

  private fun moduleFrom(p: JSONObject, old: ModuleUi): ModuleUi {
    val opts = ArrayList<String>()
    p.optJSONArray("options")?.let { a -> for (i in 0 until a.length()) opts += a.optString(i) }
    val phase = p.optString("phase", "idle")
    return old.copy(
        phase = phase,
        module = p.optString("module", ""),
        title = p.optString("module_title", ""),
        photos = p.optInt("photos", 0),
        minPhotos = p.optInt("min_photos", 0),
        maxPhotos = p.optInt("max_photos", 0),
        transcript = p.optString("transcript", ""),
        question = p.optString("question", ""),
        options = opts,
        status = p.optString("status", ""),
        hint = p.optString("hint", ""),
        said = if (phase == "idle" && old.phase != "idle") emptyList() else old.said,
        starting = "",
    )
  }

  private fun startModule(id: String) {
    if (!control.up) {
      problem("Not connected to EVO-X1, so the module can't start. Check Tailscale.", speak = true, short = "Server not connected.")
      return
    }
    val title = Bridge.state.value.modules[id] ?: id
    Bridge.update { it.copy(module = it.module.copy(starting = title)) }
    control.sendText(Envelope.build("cmd", JSONObject().put("name", "module").put("arg", id)))
    // Never leave the tile spinning: if EVO-X1 doesn't pick it up, say so and free the tile.
    scope.launch {
      delay(MODULE_START_TIMEOUT_MS)
      val m = Bridge.state.value.module
      if (m.starting == title && m.phase == "idle") {
        Bridge.update { it.copy(module = it.module.copy(starting = "")) }
        problem("EVO-X1 didn't start $title. Tap the tile to try again.")
      }
    }
  }

  private fun sendCmd(name: String) {
    when {
      name.startsWith("ai:") -> {
        scope.launch { useAi(name.removePrefix("ai:")) }
        return
      }
      name == "shots:on" || name == "shots:off" -> {
        val on = name == "shots:on"
        if (on && !prefs.sendShots) prefs.shotsSince = System.currentTimeMillis() / 1000 // only pictures from now on
        prefs.sendShots = on
        showShots()
        if (on) shots.nudge()
        return
      }
      name == "wake:on" || name == "wake:off" -> {
        prefs.wakeWord = name == "wake:on"
        if (!prefs.wakeWord) stopWake()
        scope.launch {
          if (prefs.wakeWord && wakeNets == null) withContext(Dispatchers.IO) { refreshAssist() }
          updateWake()
        }
        return
      }
    }
    if (!control.up) {
      problem("Not connected to EVO-X1.")
      return
    }
    control.sendText(Envelope.build("cmd", JSONObject().put("name", name)))
  }

  private suspend fun takePhotoForServer() {
    val jpeg = glasses.capturePhotoJpeg()
    if (jpeg == null) {
      problem("The glasses didn't take a photo.", speak = true)
      return
    }
    val sent = control.sendBinary(MediaFrame.encode(MediaFrame.KIND_JPEG, false, System.currentTimeMillis() * 1000, jpeg))
    if (!sent) problem("That photo didn't reach the server.", speak = true)
  }

  private fun notifyUser(title: String, body: String, onlyIfBackground: Boolean) {
    if (body.isBlank() || (onlyIfBackground && Bridge.uiVisible)) return
    if (Build.VERSION.SDK_INT >= 33 &&
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
      return
    }
    val open =
        PendingIntent.getActivity(
            ctx, 1, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    val n =
        NotificationCompat.Builder(ctx, GlassesBridgeApp.CHANNEL_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_glasses)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
    ctx.getSystemService(NotificationManager::class.java).notify(NOTIFY_ALERT, n)
  }

  // ------------------------------------------------------------------ glasses input and speech

  override fun onInput(event: InputEvent) {
    if (liveWanted && event is InputEvent.Capture &&
        (event.pressType == CapturePressType.HOLD || event.pressType == CapturePressType.DOUBLE_PRESS)) {
      scope.launch { stopLive() }
      return
    }
    if (liveWanted && event is InputEvent.Capture && event.pressType == CapturePressType.SHORT_PRESS) {
      // During Live a tap hushes Gemini; it must not wake the conductor, which would talk over it.
      liveAudio?.flushPlayback()
      return
    }
    val voiceChat = activeVoiceChat
    if (voiceChat != null && event is InputEvent.Capture && event.pressType == CapturePressType.SHORT_PRESS) {
      // Snap a glasses photo straight into the active AI voice chat.
      scope.launch {
        sendAiReply(voiceChat.source, voiceChat.id, "Look at this photo I just took with my glasses.",
            takePhoto = true, assistant = voiceChat.assistant, speak = true)
      }
      return
    }
    val p = JSONObject()
    when (event) {
      is InputEvent.Capture ->
          p.put("kind", "capture")
              .put(
                  "press",
                  when (event.pressType) {
                    CapturePressType.SHORT_PRESS -> "shortPress"
                    CapturePressType.HOLD -> "hold"
                    CapturePressType.DOUBLE_PRESS -> "doublePress"
                  })
      is InputEvent.Select -> p.put("kind", "select")
      is InputEvent.Back -> p.put("kind", "back")
      is InputEvent.Nav -> p.put("kind", "nav").put("direction", event.direction.name.lowercase())
      is InputEvent.Button -> p.put("kind", "button").put("press", event.button.name.lowercase())
      else -> return
    }
    control.sendText(Envelope.build("input", p))
  }

  override fun onTranscript(text: String, isFinal: Boolean) {
    // Never treat our own prompts as the user talking.
    if (speaker.busy() || liveWanted) return
    if (isFinal) {
      when (LocalCommands.match(text)) {
        LocalCommand.GO_LIVE -> {
          scope.launch { startLive() }
          return
        }
        LocalCommand.STOP_LIVE -> return
        null -> Unit
      }
      val voiceChat = activeVoiceChat
      if (voiceChat != null && listenMode == "off") {
        val norm = LocalCommands.normalize(text)
        if (norm == "stop talking" || norm == "end chat" || norm == "stop chat") {
          stopActiveVoiceChat(speak = true)
          return
        }
        scope.launch {
          sendAiReply(voiceChat.source, voiceChat.id, text, takePhoto = false,
              assistant = voiceChat.assistant, speak = true)
        }
        return
      }
    }
    if (isFinal && listenMode == "off" && Assist.addressed(text, assistChoices)) {
      scope.launch { assistTurn(text = text) }
      return
    }
    if (listenMode == "off") return
    sendSpeech(text, isFinal, "glasses")
  }

  private fun sendSpeech(text: String, isFinal: Boolean, source: String) {
    control.sendText(
        Envelope.build(
            "speech", JSONObject().put("text", text).put("final", isFinal).put("seq", speechSeq).put("source", source)))
    if (isFinal) speechSeq++
  }

  override fun onProblem(message: String, speak: Boolean) {
    problem(message, speak)
  }

  // ------------------------------------------------------------------ video

  override fun onVideoFrame(frame: VideoFrame) {
    if (!frame.isCompressed) return
    val buf = frame.buffer.duplicate()
    val data = ByteArray(buf.remaining())
    buf.get(data)
    val pts = frame.presentationTimeUs
    if (media.up) synchronized(packer) {
      if (media.queued() > MAX_VIDEO_BACKLOG) packer.resync()
      val packed = packer.pack(data, pts)
      for (f in packed.frames) {
        if (!media.sendBinary(f)) {
          packer.resync()
          break
        }
        bytes += f.size
      }
      if (packed.frames.isNotEmpty()) frames++
      if (packed.keyframe && packed.frames.isNotEmpty()) keyframeSent.value = true
      ensureStats()
    }
    grabber?.feed(data, pts, frame.width, frame.height)
  }

  override fun onVideoStopped() {
    keyframeSent.value = false
    synchronized(packer) { packer.reset() } // frames are packed on another thread
  }

  private fun ensureStats() {
    if (statsJob?.isActive == true) return
    statsJob =
        scope.launch {
          var lastFrames = frames
          var lastBytes = bytes
          while (isActive && glasses.videoWanted) {
            delay(1_000)
            val f = frames - lastFrames
            val b = bytes - lastBytes
            lastFrames = frames
            lastBytes = bytes
            media.sendText(
                Envelope.build("stats", JSONObject().put("frames", frames).put("fps", f).put("bytesPerSecond", b)))
          }
        }
  }

  private inner class MediaListener : WsLink.Listener {
    override fun onOpen() {
      packer.resync()
      keyframeSent.value = false
      media.sendText(
          Envelope.build(
              "hello",
              JSONObject()
                  .put("app", "GlassesBridge-Android")
                  .put("version", BuildConfig.VERSION_NAME)
                  .put("video", JSONObject().put("codec", "hvc1").put("fps", GlassesController.FRAME_RATE))))
    }

    override fun onText(text: String) {
      val e = Envelope.parse(text) ?: return
      if (e.type == "screen.result") {
        val d = screenResult
        if (d != null && !d.isCompleted) d.complete(e.payload) else scope.launch { showScreenResult(e.payload, fromApp = false) }
      }
    }

    override fun onDown(reason: String) {
      keyframeSent.value = false
    }
  }

  // ------------------------------------------------------------------ Read screen

  private fun readScreen() {
    if (readJob?.isActive == true) return
    if (!media.up) {
      Bridge.update { it.copy(read = ReadUi(ReadPhase.FAILED, error = "Not connected to EVO-X1. Check Tailscale.")) }
      speaker.say("Server not connected.", interrupt = false)
      return
    }
    Bridge.update { it.copy(read = ReadUi(ReadPhase.STARTING_VIDEO)) }
    readJob =
        scope.launch {
          glasses.holdVideo("read", 30_000)
          val flowing = withTimeoutOrNull(15_000) { keyframeSent.first { it } }
          if (flowing == null) {
            glasses.releaseVideo("read")
            Bridge.update {
              it.copy(read = ReadUi(ReadPhase.FAILED, error = "The glasses video didn't start. Make sure the glasses are on and unfolded."))
            }
            speaker.say("The video didn't start.", interrupt = false)
            return@launch
          }
          speaker.say("Hold still.")
          delay(400)
          val d = CompletableDeferred<JSONObject>()
          screenResult = d
          Bridge.update { it.copy(read = ReadUi(ReadPhase.READING)) }
          media.sendText(Envelope.build("screen.capture", JSONObject().put("seconds", 2)))
          val result = withTimeoutOrNull(30_000) { d.await() }
          screenResult = null
          glasses.releaseVideo("read")
          if (result == null) {
            Bridge.update { it.copy(read = ReadUi(ReadPhase.FAILED, error = "The server didn't answer in time.")) }
            speaker.say("Reading the screen timed out.", interrupt = false)
          } else {
            showScreenResult(result, fromApp = true)
          }
        }
  }

  private fun showScreenResult(p: JSONObject, fromApp: Boolean) {
    val ok = p.optString("state") == "done"
    val text = p.optString("text", "")
    val spoken = p.optBoolean("spoken", false)
    if (ok) {
      Bridge.update { it.copy(read = ReadUi(ReadPhase.DONE, text = text.ifBlank { "No text found." })) }
      if (!spoken && fromApp) {
        speaker.say(if (text.isBlank()) "I couldn't find any text." else "The screen says: " + text.take(400))
      }
    } else {
      val err = p.optString("error").ifBlank { "The server couldn't read it." }
      Bridge.update { it.copy(read = ReadUi(ReadPhase.FAILED, error = err)) }
      if (!spoken && fromApp) speaker.say("I couldn't read the screen.")
    }
  }

  // ------------------------------------------------------------------ Live

  private fun micGranted() =
      ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

  @Synchronized
  fun startLive() {
    if (liveWanted) return
    if (!micGranted()) {
      problem("Live needs the microphone permission. Open Setup and tap Allow.")
      return
    }
    if (!ensureMicType()) {
      // Android records silence for a service started in the background without the mic type.
      problem("Open Glasses Bridge once to start Live. Android blocks the mic until you do.",
          speak = true, short = "Open Glasses Bridge on the phone to start Live.")
      return
    }
    stopWake() // Live's own mic takes over
    liveWanted = true
    liveReady = false
    liveRestarts.clear()
    transcript.clear()
    Bridge.update { it.copy(live = LiveUi(LivePhase.CONNECTING)) }
    onLiveChanged?.invoke(true)

    glasses.pauseSpeech()
    speaker.commMode = true
    val audio =
        LiveAudio(
            ctx,
            onMic = { pcm -> if (liveReady) live?.sendBinary(LiveProtocol.mic(pcm)) },
            // Never send our own voice (phone prompts or Gemini's answer) back as if Mike said it.
            micAllowed = { !speaker.busy() && liveAudio?.playing != true },
            onRouteChange = { r -> scope.launch { liveRouteChanged(r) } },
            onMicFailed = { why -> scope.launch { problem(why, speak = true, short = "Live lost the mic.") } },
        )
    liveAudio = audio
    scope.launch {
      val route = audio.start()
      Bridge.update {
        it.copy(live = it.live.copy(route = if (route == LiveAudio.Route.GLASSES) "Glasses" else "Phone"))
      }
      if (route == LiveAudio.Route.PHONE) {
        problem("Glasses audio isn't connected as a headset, so Live is using the phone's mic and speaker.")
      }
    }
    grabber = LiveFrameGrabber { jpeg -> if (liveReady) live?.sendBinary(LiveProtocol.frame(jpeg)) }
    glasses.holdVideo("live")
    holdLocks(true)
    val link =
        WsLink("live", client, scope, { ServerUrl.socket(prefs.serverUrl, "/live") }, prefs::authHeaders, LiveListener())
    live = link
    link.start()
    speaker.chime("start")
  }

  @Synchronized
  fun stopLive(say: Boolean = true, now: Boolean = false) {
    if (!liveWanted) return
    liveWanted = false
    liveReady = false
    finishConductorUtterance()
    val link = live
    live = null
    link?.sendText(LiveProtocol.stopMessage())
    if (now) {
      link?.stop()
    } else {
      scope.launch {
        delay(300) // let the stop message go out first
        link?.stop()
      }
    }
    val audio = liveAudio
    liveAudio = null
    grabber?.close()
    grabber = null
    glasses.releaseVideo("live")
    speaker.commMode = false
    if (now) {
      audio?.stop() // shutting down: release the headset link before the scope goes away
    } else {
      scope.launch {
        // Hand the glasses mic back to voice commands once the headset link is released.
        withContext(Dispatchers.IO) { audio?.stop() }
        if (!liveWanted) {
          glasses.resumeSpeech()
          updateWake()
        }
      }
    }
    routeLostJob?.cancel()
    routeLostJob = null
    transcript.closeOpen()
    Bridge.update { it.copy(live = it.live.copy(phase = LivePhase.OFF, speaking = false, note = "")) }
    onLiveChanged?.invoke(false)
    if (say) speaker.chime("end")
  }

  private var routeLostJob: Job? = null

  /** The glasses' headset audio left (taken off, asleep, out of range) or came back during Live. */
  private fun liveRouteChanged(route: LiveAudio.Route) {
    if (!liveWanted) return
    routeLostJob?.cancel()
    if (route == LiveAudio.Route.GLASSES) {
      Bridge.update { it.copy(live = it.live.copy(route = "Glasses", note = "")) }
      return
    }
    Bridge.update {
      it.copy(live = it.live.copy(route = "Phone", note = "Glasses audio went away. Live ends in 30 s unless they come back."))
    }
    routeLostJob =
        scope.launch {
          delay(30_000)
          if (liveWanted && liveAudio != null && Bridge.state.value.live.route == "Phone") {
            problem("Live ended because the glasses audio went away.", speak = false)
            stopLive()
          }
        }
  }

  /** Returns true when the service may record (set by the service; true when unknown). */
  var ensureMicType: () -> Boolean = { true }

  /** The service updates its notification (and microphone type) when Live starts or stops. */
  var onLiveChanged: ((Boolean) -> Unit)? = null

  private inner class LiveListener : WsLink.Listener {
    override fun onOpen() {
      live?.sendText(LiveProtocol.startMessage())
    }

    override fun onText(text: String) {
      val ev = LiveProtocol.parse(text) ?: return
      scope.launch { onLive(ev) }
    }

    override fun onBinary(bytes: ByteArray) {
      LiveProtocol.voice(bytes)?.let { liveAudio?.play(it) }
    }

    override fun onDown(reason: String) {
      if (!liveWanted) return
      liveReady = false
      Bridge.update { it.copy(live = it.live.copy(phase = LivePhase.RECONNECTING, note = reason)) }
    }
  }

  private fun onLive(ev: LiveEvent) {
    if (!liveWanted) return
    when (ev) {
      is LiveEvent.Ready -> {
        liveReady = true
        Bridge.update { it.copy(live = it.live.copy(phase = LivePhase.READY, note = "")) }
      }
      is LiveEvent.Transcript -> {
        if (ev.role == "user" && transcript.openText("model").isNotEmpty()) transcript.closeOpen()
        if (ev.role != "user") finishConductorUtterance()
        val lines = transcript.add(ev.role, ev.text)
        Bridge.update { it.copy(live = it.live.copy(transcript = lines)) }
        if (ev.role == "user") {
          val heard = transcript.openText("user")
          if (LocalCommands.endsWithStopLive(heard)) {
            stopLive()
            return
          }
          // A module started from Live (Gemini's start_module) still needs to hear the answers.
          if (listenMode != "off") {
            sendSpeech(heard, false, "live")
            conductorSeqOpen = true
          }
        }
      }
      LiveEvent.Interrupted -> liveAudio?.flushPlayback()
      LiveEvent.TurnComplete -> {
        finishConductorUtterance()
        Bridge.update { it.copy(live = it.live.copy(transcript = transcript.closeOpen())) }
      }
      is LiveEvent.Tool -> {
        val line = "${ev.name.replace('_', ' ')}: ${ev.status}" + if (ev.summary.isNotBlank()) " (${ev.summary})" else ""
        Bridge.update { it.copy(live = it.live.copy(transcript = transcript.note(line))) }
      }
      is LiveEvent.Error -> {
        liveReady = false
        Bridge.update { it.copy(live = it.live.copy(phase = LivePhase.RECONNECTING, note = ev.message)) }
        restartGemini(ev.message)
      }
      LiveEvent.Resumed -> {
        // EVO-X1 moved to a fresh Gemini connection; the conversation carried on.
        liveReady = true
        Bridge.update { it.copy(live = it.live.copy(phase = LivePhase.READY, note = "")) }
      }
      is LiveEvent.GoAway -> Bridge.update { it.copy(live = it.live.copy(note = "Gemini is ending this session; reconnecting.")) }
      LiveEvent.Stopped -> {
        // We didn't ask (stopLive clears liveWanted first): start Gemini again.
        liveReady = false
        restartGemini("Gemini stopped")
      }
      is LiveEvent.Unknown -> Unit
    }
  }

  private fun finishConductorUtterance() {
    if (!conductorSeqOpen) return
    conductorSeqOpen = false
    val heard = transcript.openText("user")
    if (heard.isNotBlank() && listenMode != "off") sendSpeech(heard, true, "live")
  }

  private fun restartGemini(why: String) {
    val now = System.currentTimeMillis()
    liveRestarts.removeAll { now - it > 60_000 }
    if (liveRestarts.size >= 3) {
      problem("Live stopped: $why", speak = true, short = "Live stopped.")
      stopLive(say = false)
      return
    }
    liveRestarts += now
    scope.launch {
      delay(1_500L * liveRestarts.size)
      if (liveWanted) live?.sendText(LiveProtocol.startMessage())
    }
  }

  // ------------------------------------------------------------------ any AI + wake word

  @Volatile private var assistChoices: List<AiChoice> = emptyList()
  private var wake: WakeWordListener? = null
  private var wakeNets: Triple<File, File, File>? = null
  private var wakeThreshold = 0.5f
  private var assistJob: Job? = null
  private val jsonType = "application/json".toMediaType()
  // Plain requests to EVO-X1 get a hard deadline: a stalled answer must not leave the wake word waiting forever.
  private val http by lazy {
    client.newBuilder().readTimeout(45, TimeUnit.SECONDS).callTimeout(100, TimeUnit.SECONDS).pingInterval(0, TimeUnit.SECONDS).build()
  }

  private fun get(path: String): String? {
    val b = Request.Builder().url(ServerUrl.https(prefs.serverUrl, path))
    prefs.authHeaders().forEach { (k, v) -> b.header(k, v) }
    return try {
      http.newCall(b.build()).execute().use { r -> if (r.isSuccessful) r.body?.string() else null }
    } catch (e: Exception) {
      Log.w(tag, "GET $path: $e")
      null
    }
  }

  private fun getBytes(path: String): ByteArray? {
    val b = Request.Builder().url(ServerUrl.https(prefs.serverUrl, path))
    prefs.authHeaders().forEach { (k, v) -> b.header(k, v) }
    return try {
      http.newCall(b.build()).execute().use { r -> if (r.isSuccessful) r.body?.bytes() else null }
    } catch (e: Exception) {
      Log.w(tag, "GET $path: $e")
      null
    }
  }

  private fun post(path: String, json: String): String? {
    val b = Request.Builder().url(ServerUrl.https(prefs.serverUrl, path)).post(json.toRequestBody(jsonType))
    prefs.authHeaders().forEach { (k, v) -> b.header(k, v) }
    return try {
      http.newCall(b.build()).execute().use { r -> r.body?.string() }
    } catch (e: Exception) {
      Log.w(tag, "POST $path: $e")
      null
    }
  }

  // ------------------------------------------------------------------ phone photos for List It

  private val shots: ShotSync by lazy {
    ShotSync(
        ctx,
        prefs,
        scope,
        upload = { bytes, kind, taken -> uploadShot(bytes, kind, taken) },
        onState = { sent, waiting, last, note ->
          Bridge.update {
            it.copy(shots = it.shots.copy(on = prefs.sendShots, allowed = shots.allowed(), sent = sent, waiting = waiting,
                last = last.ifEmpty { it.shots.last }, note = note))
          }
        },
    )
  }

  private fun showShots() {
    Bridge.update { it.copy(shots = it.shots.copy(on = prefs.sendShots, allowed = shots.allowed(), sent = prefs.shotsSent)) }
  }

  private fun uploadShot(bytes: ByteArray, kind: String, taken: Long): String? {
    val type = (if (bytes.size > 3 && bytes[0] == 0x89.toByte()) "image/png" else "image/jpeg").toMediaType()
    val b =
        Request.Builder()
            .url(ServerUrl.https(prefs.serverUrl, "/captures"))
            .post(bytes.toRequestBody(type))
            .header("X-Capture-Kind", kind)
            .header("X-Capture-Taken", taken.toString())
    prefs.authHeaders().forEach { (k, v) -> b.header(k, v) }
    return try {
      http.newCall(b.build()).execute().use { r ->
        val body = r.body?.string().orEmpty()
        if (!r.isSuccessful) {
          Log.w(tag, "capture: ${r.code} $body")
          // A picture EVO-X1 refuses (not a JPEG or PNG, too big) is skipped, not retried forever.
          if (r.code == 400 || r.code == 413) "skipped" else null
        } else {
          val o = JSONObject(body)
          Bridge.update { it.copy(shots = it.shots.copy(folder = o.optString("folder"))) }
          o.optString("file").ifEmpty { "sent" }
        }
      }
    } catch (e: Exception) {
      Log.w(tag, "capture: $e")
      null
    }
  }

  /** Who answers, and the wake-word model files (downloaded once, checked by hash). Runs off the main thread. */
  private fun refreshAssist() {
    get("/captures.json")?.let { body ->
      runCatching { JSONObject(body).optString("folder") }.getOrNull()?.let { f ->
        Bridge.update { it.copy(shots = it.shots.copy(folder = f, allowed = shots.allowed())) }
      }
    }
    get("/assistant.json")?.let { body ->
      val (cur, list) = Assist.parseChoices(body)
      assistChoices = list
      Bridge.update { it.copy(assist = it.assist.copy(current = cur, choices = list)) }
    }
    refreshAiFeed()
    if (!prefs.wakeWord) return
    val info = get("/wakeword.json")?.let { runCatching { JSONObject(it) }.getOrNull() } ?: return
    val phrase = info.optString("phrase", "")
    if (!info.optBoolean("ready", false)) {
      Bridge.update { it.copy(assist = it.assist.copy(phrase = phrase, wake = info.optString("why", "Wake word models aren't on EVO-X1 yet."))) }
      return
    }
    val dir = File(ctx.filesDir, "wakeword").apply { mkdirs() }
    val files = info.optJSONArray("files") ?: return
    val local = HashMap<String, File>()
    for (i in 0 until files.length()) {
      val f = files.optJSONObject(i) ?: continue
      val name = f.optString("name")
      if (!Regex("[A-Za-z0-9._-]+\\.tflite").matches(name)) return
      val file = File(dir, name)
      if (!file.exists() || sha256(file.readBytes()) != f.optString("sha256")) {
        val bytes = getBytes("/wakeword/$name") ?: return
        if (sha256(bytes) != f.optString("sha256")) return
        file.writeBytes(bytes)
      }
      local[name] = file
    }
    val feats = info.optJSONArray("features")
    val mel = feats?.optString(0)?.let { local[it] } ?: return
    val emb = feats?.optString(1)?.let { local[it] } ?: return
    val model = local[info.optString("model")] ?: return
    wakeThreshold = info.optDouble("threshold", 0.5).toFloat()
    val changed = wakeNets != Triple(mel, emb, model)
    wakeNets = Triple(mel, emb, model)
    Bridge.update { it.copy(assist = it.assist.copy(phrase = phrase)) }
    if (changed) stopWake() // a new model: listen with it
  }

  private fun sha256(b: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

  /** Starts or stops the wake-word listener to match the setting and what else has the mic. */
  @Synchronized
  private fun updateWake() {
    val nets = wakeNets
    val why =
        when {
          !prefs.wakeWord -> "off"
          liveWanted -> "paused for Live"
          // Only while the glasses are connected: no always-on mic (or battery) when they're folded or away.
          Bridge.state.value.glasses.session != "started" -> "waits for the glasses"
          !micGranted() -> "needs the microphone permission"
          nets == null -> "waiting for EVO-X1"
          !ensureMicType() -> "open the app once to turn it on"
          else -> null
        }
    if (why != null) {
      if (why != "paused for Live") stopWake()
      Bridge.update { it.copy(assist = it.assist.copy(wake = why)) }
      return
    }
    if (wake?.listening == true) return
    val n =
        try {
          TfliteNets(nets!!.first, nets.second, nets.third)
        } catch (e: Exception) {
          Log.w(tag, "wake models: $e")
          Bridge.update { it.copy(assist = it.assist.copy(wake = "the wake word model didn't load")) }
          return
        }
    val w =
        WakeWordListener(
            ctx,
            n,
            wakeThreshold,
            allowed = { !liveWanted && !speaker.busy() && assistJob?.isActive != true },
            onWake = { scope.launch { onWakeWord() } },
            onQuestion = { pcm -> scope.launch { onQuestion(pcm) } },
            onFailed = { why2 -> scope.launch { problem(why2); stopWake(); Bridge.update { it.copy(assist = it.assist.copy(wake = "stopped")) } } },
        )
    if (w.start()) {
      wake = w
      Bridge.update { it.copy(assist = it.assist.copy(wake = "listening")) }
    } else {
      n.close()
      Bridge.update { it.copy(assist = it.assist.copy(wake = "the phone mic is busy")) }
    }
  }

  private fun stopWake() {
    val w = wake ?: return
    wake = null
    w.stop()
    if (Bridge.state.value.assist.wake == "listening") Bridge.update { it.copy(assist = it.assist.copy(wake = "off")) }
  }

  private fun onWakeWord() {
    speaker.chime("listen")
    Bridge.update { it.copy(assist = it.assist.copy(busy = "Listening...", heard = "", answer = "")) }
  }

  private fun onQuestion(pcm: ShortArray?) {
    if (pcm == null) {
      Bridge.update { it.copy(assist = it.assist.copy(busy = "")) }
      speaker.chime("end")
      return
    }
    assistTurn(wav = Wav.of(pcm))
  }

  /** One question to whichever AI answers: words heard by the glasses, or a clip from the phone mic. */
  private fun assistTurn(text: String? = null, wav: ByteArray? = null) {
    if (assistJob?.isActive == true) return
    assistJob =
        scope.launch {
          Bridge.update { it.copy(assist = it.assist.copy(busy = "Thinking...")) }
          var reply = withContext(Dispatchers.IO) { post("/assistant/turn", Assist.turnBody(text, wav)) }
              ?.let { Assist.parseReply(it) } ?: AssistReply(error = "I couldn't reach EVO-X1.")
          if (reply.needPhoto) {
            Bridge.update { it.copy(assist = it.assist.copy(busy = "Taking a look...", heard = reply.heard)) }
            val jpeg = glasses.capturePhotoJpeg()
            reply =
                if (jpeg == null) {
                  AssistReply(heard = reply.heard, error = "I couldn't get a picture from the glasses.")
                } else {
                  withContext(Dispatchers.IO) { post("/assistant/turn", Assist.turnBody(reply.heard, null, jpeg)) }
                      ?.let { Assist.parseReply(it) } ?: AssistReply(heard = reply.heard, error = "I couldn't reach EVO-X1.")
                }
          }
          val line = reply.answer.ifBlank { reply.error }
          if (line.isNotBlank()) speaker.say(line)
          Bridge.update {
            it.copy(
                assist =
                    it.assist.copy(
                        busy = "",
                        heard = reply.heard,
                        answer = line,
                        who = reply.say.ifBlank { reply.who },
                        current = if (reply.switched) reply.who else it.assist.current,
                    ))
          }
          withContext(Dispatchers.IO) { refreshAiFeed() }
        }
  }

  private suspend fun useAi(name: String) {
    val body = withContext(Dispatchers.IO) { post("/assistant/use", JSONObject().put("name", name).toString()) } ?: return
    val (cur, list) = Assist.parseChoices(body)
    if (cur.isNotEmpty()) {
      assistChoices = list.ifEmpty { assistChoices }
      Bridge.update { it.copy(assist = it.assist.copy(current = cur)) }
    }
  }

  // ------------------------------------------------------------------ AI hub (projects, chats, follow-ups)

  private fun refreshAiFeed() {
    Bridge.update { it.copy(aiHub = it.aiHub.copy(loading = true, error = "")) }
    val raw = get("/ai/chats")
    if (raw == null) {
      Bridge.update { it.copy(aiHub = it.aiHub.copy(loading = false, error = "Couldn't load chats from EVO-X1.")) }
      return
    }
    val feed = AiHub.parseFeed(raw)
    Bridge.update {
      it.copy(
          aiHub =
              it.aiHub.copy(
                  loading = false,
                  heliosOnline = feed.heliosOnline,
                  projects = feed.projects,
                  chats = feed.chats,
                  error = "",
              ))
    }
  }

  private fun openAiChatArg(arg: String) {
    val parts = arg.split("|", limit = 2)
    if (parts.size != 2) return
    openAiChat(parts[0], parts[1])
  }

  private fun openAiChat(source: String, id: String) {
    scope.launch(Dispatchers.IO) {
      Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = true, error = "")) }
      val raw = get("/ai/chats/$source/$id")
      val detail = raw?.let { AiHub.parseDetail(it) }
      if (detail == null) {
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, error = "Couldn't open that chat.")) }
      } else {
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, openChat = detail, error = "")) }
      }
    }
  }

  private fun createAiChatArg(arg: String) {
    val o = runCatching { JSONObject(arg) }.getOrNull() ?: return
    val assistant = o.optString("assistant", "claude").ifBlank { "claude" }
    val project = o.optString("project", "")
    val title = o.optString("title", "")
    scope.launch(Dispatchers.IO) {
      Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = true, error = "")) }
      val raw = post("/ai/chats", AiHub.createBody(assistant, project, title))
      val detail = raw?.let { AiHub.parseDetail(it) }
      if (detail == null) {
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, error = "Couldn't start a new chat.")) }
      } else {
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, openChat = detail, error = "")) }
        refreshAiFeed()
      }
    }
  }

  private fun replyAiChatArg(arg: String) {
    val o = runCatching { JSONObject(arg) }.getOrNull() ?: return
    val source = o.optString("source", "glasses")
    val id = o.optString("id", "")
    val text = o.optString("text", "")
    val takePhoto = o.optBoolean("take_photo", false)
    val assistant = o.optString("assistant", "")
    val speak = o.optBoolean("speak", false)
    if (id.isBlank() || text.isBlank()) return
    scope.launch { sendAiReply(source, id, text, takePhoto, assistant, speak) }
  }

  private fun startAiTalkArg(arg: String) {
    val o = runCatching { JSONObject(arg) }.getOrNull() ?: return
    val source = o.optString("source", "glasses")
    val id = o.optString("id", "")
    val assistant = o.optString("assistant", "claude").ifBlank { "claude" }
    val project = o.optString("project", "")
    val title = o.optString("title", "")
    scope.launch {
      var targetSource = source
      var targetId = id
      if (targetId.isBlank()) {
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = true, error = "")) }
        val created =
            withContext(Dispatchers.IO) {
              post("/ai/chats", AiHub.createBody(assistant, project, title.ifBlank { "Talk to ${AiHub.appLabel(assistant)}" }))
            }?.let { AiHub.parseDetail(it) }
        if (created == null) {
          Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, error = "Couldn't start ${AiHub.appLabel(assistant)} chat.")) }
          return@launch
        }
        targetSource = created.source
        targetId = created.id
        Bridge.update { it.copy(aiHub = it.aiHub.copy(openLoading = false, openChat = created, error = "")) }
        withContext(Dispatchers.IO) { refreshAiFeed() }
      }
      activeVoiceChat = ActiveVoiceChat(targetSource, targetId, assistant, title)
      Bridge.update { it.copy(aiHub = it.aiHub.copy(activeVoiceChatKey = "$targetSource|$targetId")) }
      if (assistant != "antigravity") useAi(assistant)
      speaker.chime("listen")
      speaker.say("Talking to ${AiHub.appLabel(assistant)}. Speak anytime, or press the capture button to send a photo.", interrupt = true)
    }
  }

  private fun stopActiveVoiceChat(speak: Boolean) {
    val had = activeVoiceChat != null
    activeVoiceChat = null
    Bridge.update { it.copy(aiHub = it.aiHub.copy(activeVoiceChatKey = "")) }
    if (had && speak) speaker.say("Ended voice chat.", interrupt = true)
  }

  private suspend fun sendAiReply(
      source: String,
      id: String,
      text: String,
      takePhoto: Boolean,
      assistant: String,
      speak: Boolean,
  ) {
    if (aiReplyJob?.isActive == true) return
    aiReplyJob =
        scope.launch {
          var jpeg: ByteArray? = null
          val wantsVision = takePhoto || (assistant != "antigravity" && text.contains(Regex("\\b(look|see|this|photo|picture|read|holding|label|sign|screen)\\b", RegexOption.IGNORE_CASE)))
          if (wantsVision && Bridge.state.value.glasses.connected) {
            Bridge.update { it.copy(aiHub = it.aiHub.copy(replyBusy = "Taking glasses photo...", error = "")) }
            jpeg = glasses.capturePhotoJpeg()
          }
          Bridge.update { it.copy(aiHub = it.aiHub.copy(replyBusy = "Waiting for ${AiHub.appLabel(assistant)}...", error = "")) }
          val body = AiHub.replyBody(text = text, jpeg = jpeg, takePhoto = takePhoto && jpeg == null, assistant = assistant.ifBlank { null })
          val raw = withContext(Dispatchers.IO) { post("/ai/chats/$source/$id/reply", body) }
          val rep = raw?.let { AiHub.parseReply(it) } ?: com.mikebever.glassesbridge.core.AiReplyResult(error = "Couldn't reach EVO-X1.")
          val line = rep.answer.ifBlank { rep.error }
          if (speak && line.isNotBlank()) speaker.say(line, interrupt = true)
          if (rep.error.isNotBlank()) {
            Bridge.update { it.copy(aiHub = it.aiHub.copy(replyBusy = "", error = rep.error)) }
          } else {
            // Refresh chat detail and feed so the new messages and photos appear immediately.
            val freshRaw = withContext(Dispatchers.IO) { get("/ai/chats/$source/$id") }
            val freshDetail: AiChatDetail? = freshRaw?.let { AiHub.parseDetail(it) }
            Bridge.update { st ->
              st.copy(
                  aiHub =
                      st.aiHub.copy(
                          replyBusy = "",
                          error = "",
                          openChat = freshDetail ?: st.aiHub.openChat,
                      ))
            }
            withContext(Dispatchers.IO) { refreshAiFeed() }
          }
        }
  }

  // ------------------------------------------------------------------ summary for the notification

  fun summary(s: UiState): String =
      when {
        s.live.phase == LivePhase.READY -> "Live is on"
        s.live.phase != LivePhase.OFF -> "Live: connecting..."
        s.control == LinkStatus.UP && s.glasses.connected -> "Connected to glasses and EVO-X1"
        s.control == LinkStatus.UP -> "EVO-X1 connected; glasses not connected"
        s.server.reach == ServerReach.NOT_ALLOWED -> "EVO-X1 refused this phone"
        else -> "Reconnecting to EVO-X1..."
      }

  companion object {
    const val MODULE_START_TIMEOUT_MS = 20_000L
    const val ACTION_LIVE_TOGGLE = "live_toggle"
    const val ACTION_LIVE_START = "live_start"
    const val ACTION_LIVE_STOP = "live_stop"
    const val ACTION_READ_SCREEN = "read_screen"
    const val ACTION_MODULE = "module"
    const val ACTION_CMD = "cmd"
    const val ACTION_REFRESH = "refresh"
    const val ACTION_SETTINGS = "settings"
    const val ACTION_RESTART_GLASSES = "restart_glasses"
    const val ACTION_AI_REFRESH = "ai_refresh"
    const val ACTION_AI_OPEN = "ai_open"
    const val ACTION_AI_CLOSE = "ai_close"
    const val ACTION_AI_NEW = "ai_new"
    const val ACTION_AI_REPLY = "ai_reply"
    const val ACTION_AI_TALK = "ai_talk"
    const val ACTION_AI_TALK_STOP = "ai_talk_stop"
    const val NOTIFY_ALERT = 2
    private const val MAX_VIDEO_BACKLOG = 1_500_000L
  }
}
