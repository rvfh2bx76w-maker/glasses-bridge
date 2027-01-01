package com.mikebever.glassesbridge.glasses

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.Log
import com.meta.wearable.dat.camera.Camera
import com.meta.wearable.dat.camera.addCamera
import com.meta.wearable.dat.camera.removeCamera
import com.meta.wearable.dat.camera.types.PhotoData
import com.meta.wearable.dat.camera.types.StreamConfiguration
import com.meta.wearable.dat.camera.types.StreamError
import com.meta.wearable.dat.camera.types.StreamState
import com.meta.wearable.dat.camera.types.VideoFrame
import com.meta.wearable.dat.camera.types.VideoQuality
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.session.DeviceSession
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.DeviceSessionError
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.inputs.Inputs
import com.meta.wearable.dat.inputs.addInputs
import com.meta.wearable.dat.inputs.removeInputs
import com.meta.wearable.dat.inputs.types.InputEvent
import com.meta.wearable.dat.inputs.types.InputsConfiguration
import com.meta.wearable.dat.speech.Speech
import com.meta.wearable.dat.speech.SpeechConfiguration
import com.meta.wearable.dat.speech.addSpeech
import com.meta.wearable.dat.speech.removeSpeech
import com.mikebever.glassesbridge.core.Backoff
import com.mikebever.glassesbridge.core.Registration
import com.mikebever.glassesbridge.core.Tri
import com.mikebever.glassesbridge.service.Bridge
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Owns the one DAT device session: hands-free Inputs + Speech while idle, and the camera stream
 * only while something needs video (Live, Read screen, a photo, the server asking).
 */
class GlassesController(private val scope: CoroutineScope, private val listener: Listener) {
  interface Listener {
    fun onVideoFrame(frame: VideoFrame)

    fun onVideoStopped()

    fun onInput(event: InputEvent)

    fun onTranscript(text: String, isFinal: Boolean)

    fun onCapabilitiesChanged()

    /** A problem in plain words; [speak] for the short ones worth hearing in the glasses. */
    fun onProblem(message: String, speak: Boolean)
  }

  private val tag = "GB.Glasses"
  private val selector = AutoDeviceSelector()

  @Volatile private var handsFree = true
  @Volatile private var running = false

  private var session: DeviceSession? = null
  private var sessionJobs = ArrayList<Job>()
  private var sessionBackoff = Backoff(baseMs = 2_000, maxMs = 30_000)
  private var retrySessionJob: Job? = null
  private var inputs: Inputs? = null
  private var speech: Speech? = null
  @Volatile private var speechPaused = false

  private var camera: Camera? = null
  private var cameraJobs = ArrayList<Job>()
  private var watchdog: Job? = null
  private var stuckRetries = 0
  private val _streamState = MutableStateFlow(StreamState.STOPPED)
  val streamState: StateFlow<StreamState> = _streamState

  /** reason -> expiry (epoch ms), Long.MAX_VALUE = until released. */
  private val demand = HashMap<String, Long>()
  private var quietFailures = 0
  private var demandTicker: Job? = null

  val speechAvailable: Boolean
    get() = speech != null

  val inputsAvailable: Boolean
    get() = inputs != null

  val videoWanted: Boolean
    get() = synchronized(demand) { demand.isNotEmpty() }

  fun start() {
    if (running) return
    running = true
    demandTicker =
        scope.launch {
          while (isActive) {
            delay(1_000)
            tickDemand()
          }
        }
    scope.launch {
      // React to registration and to the glasses coming and going (not to every screen update).
      Bridge.state
          .map { Triple(it.glasses.registration, it.glasses.devices > 0, it.glasses.connected) }
          .distinctUntilChanged()
          .collect {
            if (running && session == null) {
              sessionBackoff.reset()
              retrySessionJob?.cancel()
              ensureSession()
            }
          }
    }
  }

  fun stop() {
    running = false
    demandTicker?.cancel()
    retrySessionJob?.cancel()
    synchronized(demand) { demand.clear() }
    stopCamera()
    endSession()
  }

  private fun wantSession(reg: Registration, devices: Int): Boolean =
      Dat.ready && reg == Registration.REGISTERED && devices > 0 && (handsFree || videoWanted)

  /** Called when hands-free is switched; attaches or drops the idle capabilities. */
  fun setHandsFree(on: Boolean) {
    handsFree = on
    val s = session ?: return ensureSession()
    if (s.state.value != DeviceSessionState.STARTED) return
    if (on) attachIdleCapabilities(s) else detachIdleCapabilities(s)
  }

  // ---------------------------------------------------------------- session

  @Synchronized
  fun ensureSession() {
    if (!running || session != null || !Dat.ready) return
    val g = Bridge.state.value.glasses
    if (!wantSession(g.registration, g.devices)) return
    Wearables.createSession(selector)
        .fold(
            onSuccess = { s ->
              session = s
              watchSession(s)
              Bridge.glasses { it.copy(session = "starting") }
              s.start()
            },
            onFailure = { error, _ ->
              Log.w(tag, "createSession: ${error.description}")
              Bridge.glasses { it.copy(session = "off") }
              if (!quiet(error)) {
                listener.onProblem(sessionWords(error), speak = false)
              } else if (error != DeviceSessionError.DWA_OUT_OF_STU_RANGE && ++quietFailures == 3) {
                // Quiet once or twice (glasses folded, asleep); more often usually means Meta AI isn't running.
                listener.onProblem("The glasses aren't reaching this app. Open the Meta AI app and check the glasses are connected.", speak = false)
              }
              scheduleSessionRetry()
            },
        )
  }

  private fun watchSession(s: DeviceSession) {
    sessionJobs +=
        scope.launch {
          s.state.collect { st ->
            Bridge.glasses { it.copy(session = st.name.lowercase()) }
            when (st) {
              DeviceSessionState.STARTED -> {
                sessionBackoff.reset()
                quietFailures = 0
                attachIdleCapabilities(s)
                if (videoWanted) startCamera()
              }
              DeviceSessionState.STOPPED -> onSessionStopped(s)
              else -> Unit
            }
          }
        }
    sessionJobs +=
        scope.launch {
          s.errors.collect { error ->
            Log.w(tag, "session error: ${error.description}")
            // "Not connected" is already on the status strip; only say what needs a person.
            if (!quiet(error) || videoWanted) {
              listener.onProblem(sessionWords(error), speak = videoWanted && error == DeviceSessionError.DEVICE_NOT_WORN)
            }
          }
        }
  }

  @Synchronized
  private fun onSessionStopped(s: DeviceSession) {
    if (session !== s) return
    sessionJobs.forEach { it.cancel() }
    sessionJobs.clear()
    clearCameraRefs()
    inputs = null
    speech = null
    session = null
    Bridge.glasses { it.copy(session = "off", speech = false, inputs = false, video = "off") }
    listener.onCapabilitiesChanged()
    scheduleSessionRetry()
  }

  private fun scheduleSessionRetry() {
    if (!running) return
    retrySessionJob?.cancel()
    retrySessionJob =
        scope.launch {
          delay(sessionBackoff.next())
          ensureSession()
        }
  }

  private fun endSession() {
    val s = session ?: return
    sessionJobs.forEach { it.cancel() }
    sessionJobs.clear()
    inputs = null
    speech = null
    session = null
    try {
      s.stop()
    } catch (e: Exception) {
      Log.w(tag, "session stop: $e")
    }
    Bridge.glasses { it.copy(session = "off", speech = false, inputs = false, video = "off") }
  }

  /** Stops everything and starts a fresh session (streams can stick after a phone restart). */
  fun restartSession() {
    stopCamera()
    endSession()
    sessionBackoff.reset()
    scope.launch {
      delay(1_000)
      ensureSession()
    }
  }

  // ---------------------------------------------------------------- inputs + speech

  private fun attachIdleCapabilities(s: DeviceSession) {
    if (!handsFree) return
    if (inputs == null) {
      s.addInputs(InputsConfiguration())
          .fold(
              onSuccess = { i ->
                inputs = i
                sessionJobs += scope.launch { i.events.collect { listener.onInput(it) } }
                Bridge.glasses { it.copy(inputs = true) }
                listener.onCapabilitiesChanged()
              },
              onFailure = { error, _ ->
                if (error != DeviceSessionError.CAPABILITY_ALREADY_ADDED) Log.w(tag, "inputs: ${error.description}")
              },
          )
    }
    if (speech == null) {
      scope.launch {
        if (Dat.permission(Permission.MICROPHONE) != Tri.YES) {
          Bridge.glasses { it.copy(mic = Tri.NO, speech = false) }
          return@launch
        }
        if (session !== s || speech != null) return@launch
        s.addSpeech(SpeechConfiguration())
            .fold(
                onSuccess = { sp ->
                  speech = sp
                  sessionJobs +=
                      scope.launch {
                        sp.transcriptions.collect { result ->
                          result ?: return@collect
                          if (!speechPaused && result.text.isNotBlank()) {
                            listener.onTranscript(result.text, result.isFinal)
                          }
                        }
                      }
                  if (!speechPaused) {
                    sp.start().onFailure { error, _ -> Log.w(tag, "speech start: ${error.description}") }
                  }
                  Bridge.glasses { it.copy(speech = true, mic = Tri.YES) }
                  listener.onCapabilitiesChanged()
                },
                onFailure = { error, _ ->
                  if (error != DeviceSessionError.CAPABILITY_ALREADY_ADDED) Log.w(tag, "speech: ${error.description}")
                },
            )
      }
    }
  }

  private fun detachIdleCapabilities(s: DeviceSession) {
    if (speech != null) {
      speech?.stop()
      s.removeSpeech()
      speech = null
    }
    if (inputs != null) {
      s.removeInputs()
      inputs = null
    }
    Bridge.glasses { it.copy(speech = false, inputs = false) }
    listener.onCapabilitiesChanged()
  }

  /** Frees the glasses mic (Live uses it over the headset link). */
  fun pauseSpeech() {
    speechPaused = true
    try {
      speech?.stop()
    } catch (e: Exception) {
      Log.w(tag, "speech stop: $e")
    }
  }

  fun resumeSpeech() {
    speechPaused = false
    speech?.start()?.onFailure { error, _ -> Log.w(tag, "speech resume: ${error.description}") }
  }

  // ---------------------------------------------------------------- video demand

  /** Keeps video running for [reason] for [ms] (null = until [releaseVideo]). */
  fun holdVideo(reason: String, ms: Long? = null) {
    val until = if (ms == null) Long.MAX_VALUE else System.currentTimeMillis() + ms
    synchronized(demand) { demand[reason] = until }
    if (session == null) ensureSession() else startCamera()
  }

  fun releaseVideo(reason: String) {
    synchronized(demand) { demand.remove(reason) }
  }

  private var idleSince = 0L

  private fun tickDemand() {
    val now = System.currentTimeMillis()
    val empty =
        synchronized(demand) {
          demand.entries.removeAll { it.value < now }
          demand.isEmpty()
        }
    if (empty && camera != null) {
      if (idleSince == 0L) idleSince = now
      if (now - idleSince > 3_000) stopCamera()
    } else {
      idleSince = 0L
    }
    if (empty && !handsFree && session != null && camera == null) endSession()
  }

  // ---------------------------------------------------------------- camera

  @Synchronized
  private fun startCamera() {
    val s = session ?: return
    if (camera != null || s.state.value != DeviceSessionState.STARTED) return
    scope.launch {
      when (Dat.permission(Permission.CAMERA)) {
        Tri.YES -> Unit
        else -> {
          Bridge.glasses { it.copy(camera = Tri.NO) }
          listener.onProblem("Glasses camera isn't allowed yet. Open Setup and tap Allow.", speak = true)
          synchronized(demand) { demand.clear() } // no reason can be met without the permission
          return@launch
        }
      }
      synchronized(this@GlassesController) {
        if (camera != null || session !== s) return@launch
        s.addCamera(StreamConfiguration(videoQuality = VideoQuality.MEDIUM, frameRate = FRAME_RATE, compressVideo = true))
            .fold(
                onSuccess = { cam ->
                  camera = cam
                  val stream = cam.stream
                  cameraJobs +=
                      scope.launch(Dispatchers.Default) { stream.videoStream.collect { listener.onVideoFrame(it) } }
                  cameraJobs +=
                      scope.launch {
                        stream.state.collect { st ->
                          _streamState.value = st
                          Bridge.glasses { it.copy(video = st.name.lowercase()) }
                          if (st == StreamState.STREAMING) stuckRetries = 0
                          if (st == StreamState.CLOSED) onCameraClosed(cam)
                        }
                      }
                  cameraJobs +=
                      scope.launch {
                        stream.errorStream.collect { e ->
                          Log.w(tag, "stream error: ${e.description}")
                          if (e != StreamError.STREAM_ERROR) listener.onProblem(streamWords(e), speak = true)
                        }
                      }
                  stream.start().onFailure { e, _ ->
                    listener.onProblem(streamWords(e), speak = false)
                    stopCamera()
                  }
                  watchForStuckStream(cam)
                },
                onFailure = { error, _ ->
                  if (error == DeviceSessionError.CAPABILITY_ALREADY_ADDED) {
                    s.removeCamera()
                  } else {
                    listener.onProblem(sessionWords(error), speak = false)
                  }
                },
            )
      }
    }
  }

  /** Known issue: after a phone restart a stream can stay in STARTING. Retry once, then restart the session. */
  private fun watchForStuckStream(cam: Camera) {
    watchdog?.cancel()
    watchdog =
        scope.launch {
          val ok = withTimeoutOrNull(12_000) { _streamState.first { it == StreamState.STREAMING } }
          if (ok != null || camera !== cam) return@launch
          stuckRetries++
          Log.w(tag, "stream stuck (try $stuckRetries)")
          stopCamera()
          if (stuckRetries >= 2) {
            stuckRetries = 0
            listener.onProblem("Glasses video didn't start. Fold and unfold the glasses, then try again.", speak = true)
            // Drop one-off asks (a photo, a screen read) but keep Live's: the restarted session
            // starts the camera again for it, so Live doesn't go blind for the rest of the call.
            synchronized(demand) { demand.keys.retainAll(setOf("live")) }
            restartSession()
          } else {
            delay(800)
            if (videoWanted) startCamera()
          }
        }
  }

  private fun onCameraClosed(cam: Camera) {
    if (camera !== cam) return
    stopCamera()
    if (videoWanted) scope.launch {
      delay(1_000)
      startCamera()
    }
  }

  @Synchronized
  fun stopCamera() {
    val cam = camera ?: return
    watchdog?.cancel()
    clearCameraRefs()
    try {
      cam.stop()
    } catch (e: Exception) {
      Log.w(tag, "camera stop: $e")
    }
    session?.let { s -> if (s.state.value == DeviceSessionState.STARTED || s.state.value == DeviceSessionState.PAUSED) s.removeCamera() }
  }

  private fun clearCameraRefs() {
    cameraJobs.forEach { it.cancel() }
    cameraJobs.clear()
    if (camera != null) {
      camera = null
      _streamState.value = StreamState.STOPPED
      Bridge.glasses { it.copy(video = "off") }
      listener.onVideoStopped()
    }
  }

  private fun quiet(e: DeviceSessionError) =
      e == DeviceSessionError.NOT_REGISTERED ||
          e == DeviceSessionError.NO_ELIGIBLE_DEVICE ||
          e == DeviceSessionError.DEVICE_DISCONNECTED ||
          e == DeviceSessionError.DWA_OUT_OF_STU_RANGE

  // ---------------------------------------------------------------- photo

  /** A still from the glasses as JPEG, starting video for it if needed. Null when it failed. */
  suspend fun capturePhotoJpeg(): ByteArray? {
    val wasStreaming = _streamState.value == StreamState.STREAMING
    holdVideo("photo", 20_000)
    val streaming = withTimeoutOrNull(12_000) { _streamState.first { it == StreamState.STREAMING } }
    if (streaming == null) return null
    if (!wasStreaming) delay(1_000) // let exposure settle on a stream that just started
    val cam = camera ?: return null
    var out: ByteArray? = null
    cam.stream
        .capturePhoto()
        .onSuccess { photo ->
          out =
              toJpeg(
                  when (photo) {
                    is PhotoData.Bitmap -> photo.bitmap
                    is PhotoData.HEIC -> {
                      val buf = photo.data.duplicate()
                      val bytes = ByteArray(buf.remaining())
                      buf.get(bytes)
                      BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                    }
                  })
        }
        .onFailure { e, _ -> Log.w(tag, "capturePhoto: ${e.description}") }
    return out
  }

  private fun toJpeg(bitmap: Bitmap?): ByteArray? {
    bitmap ?: return null
    val bos = ByteArrayOutputStream()
    bitmap.compress(Bitmap.CompressFormat.JPEG, 90, bos)
    return bos.toByteArray()
  }

  suspend fun awaitStreaming(timeoutMs: Long): Boolean =
      withContext(Dispatchers.Default) {
        withTimeoutOrNull(timeoutMs) { _streamState.first { it == StreamState.STREAMING } } != null
      }

  // ---------------------------------------------------------------- words

  private fun sessionWords(e: DeviceSessionError): String =
      when (e) {
        DeviceSessionError.DEVICE_NOT_WORN -> "Put the glasses on."
        DeviceSessionError.NO_ELIGIBLE_DEVICE,
        DeviceSessionError.DEVICE_DISCONNECTED -> "Glasses aren't connected. Unfold them and check Bluetooth."
        DeviceSessionError.NOT_REGISTERED -> "Connect to Meta AI first (Setup)."
        DeviceSessionError.CAPABILITY_DENIED -> "Meta AI didn't allow that. Check Setup."
        DeviceSessionError.DAT_APP_ON_THE_GLASSES_UPDATE_REQUIRED -> "The glasses need an update in Meta AI."
        DeviceSessionError.THERMAL_CRITICAL,
        DeviceSessionError.THERMAL_EMERGENCY -> "The glasses are too hot. Let them cool down."
        DeviceSessionError.BATTERY_CRITICAL -> "Glasses battery is too low."
        else -> "Glasses: ${e.description}"
      }

  private fun streamWords(e: StreamError): String =
      when (e) {
        StreamError.HINGE_CLOSED -> "The glasses are folded."
        StreamError.THERMAL_HOT -> "The glasses are too hot for video."
        StreamError.BATTERY_LOW -> "Glasses battery is too low for video."
        StreamError.PERMISSIONS_DENIED -> "Glasses camera isn't allowed. Open Setup."
        StreamError.TIMEOUT -> "Glasses video timed out."
        else -> "Glasses video stopped."
      }

  companion object {
    const val FRAME_RATE = 24
  }
}
