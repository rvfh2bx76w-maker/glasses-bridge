package com.mikebever.glassesbridge.audio

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.core.content.ContextCompat
import com.mikebever.glassesbridge.core.LiveProtocol
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.delay

/**
 * Live audio over the glasses' headset (HFP/SCO) link: mic in at 16 kHz, Gemini's voice out at 24 kHz.
 * DAT's own stream audio mutes the glasses speaker, so Live uses the call path instead.
 */
class LiveAudio(
    context: Context,
    private val onMic: (ByteArray) -> Unit,
    private val micAllowed: () -> Boolean,
    /** Where audio goes changed after start (glasses taken off, asleep, back again). */
    private val onRouteChange: (Route) -> Unit = {},
    /** The mic stopped working and couldn't be brought back. */
    private val onMicFailed: (String) -> Unit = {},
) {
  enum class Route {
    GLASSES,
    PHONE,
  }

  private val tag = "GB.LiveAudio"
  private val ctx = context.applicationContext
  private val am = ctx.getSystemService(AudioManager::class.java)
  private var record: AudioRecord? = null
  private var track: AudioTrack? = null
  private var aec: AcousticEchoCanceler? = null
  private var ns: NoiseSuppressor? = null
  private var micThread: Thread? = null
  private var playThread: Thread? = null
  private val playQueue = LinkedBlockingQueue<ByteArray>()
  @Volatile private var running = false
  @Volatile private var lastVoiceAt = 0L
  private var device: AudioDeviceInfo? = null
  private var usedLegacySco = false
  private var deviceCallback: AudioDeviceCallback? = null

  /** True while Gemini's voice is playing (or was a moment ago). */
  val playing: Boolean
    get() = playQueue.isNotEmpty() || System.currentTimeMillis() - lastVoiceAt < 300

  /** Routes audio to the glasses and starts the mic. Returns where the audio actually goes. */
  suspend fun start(): Route {
    if (running) return if (device != null || usedLegacySco) Route.GLASSES else Route.PHONE
    running = true
    am.mode = AudioManager.MODE_IN_COMMUNICATION
    val route = routeToHeadset()
    if (!running) return route // stopped while the headset link came up
    startTrack()
    startMic()
    watchDevices()
    return route
  }

  /** The glasses' headset device: one named like the glasses first, then any Bluetooth headset. */
  private fun pickHeadset(): AudioDeviceInfo? {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return null
    val heads =
        am.availableCommunicationDevices.filter {
          it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO || it.type == AudioDeviceInfo.TYPE_BLE_HEADSET
        }
    return heads.firstOrNull { looksLikeGlasses(it.productName?.toString()) }
        ?: heads.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
        ?: heads.firstOrNull()
  }

  private suspend fun routeToHeadset(): Route {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
      val pick = pickHeadset()
      if (pick == null) {
        Log.w(tag, "no headset device; using the phone speaker")
        usePhoneSpeaker()
        return Route.PHONE
      }
      if (!am.setCommunicationDevice(pick)) {
        Log.w(tag, "setCommunicationDevice refused")
        usePhoneSpeaker()
        return Route.PHONE
      }
      // The headset link takes a moment to come up. If it never does, say so instead of "Glasses".
      repeat(30) {
        if (am.communicationDevice?.id == pick.id) {
          device = pick
          return Route.GLASSES
        }
        delay(100)
      }
      Log.w(tag, "headset link didn't come up; using the phone speaker")
      usePhoneSpeaker()
      return Route.PHONE
    }
    if (!legacyScoOn()) return Route.PHONE
    usedLegacySco = true
    delay(1_500)
    return Route.GLASSES
  }

  /** Calls use the earpiece by default; Live on the phone should be heard, so use the speaker. */
  private fun usePhoneSpeaker() {
    device = null
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
      am.availableCommunicationDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }?.let {
        am.setCommunicationDevice(it)
      }
    }
    record?.setPreferredDevice(null)
    track?.setPreferredDevice(null)
  }

  /** Follows the glasses: moves audio to the phone when they go away and back when they return. */
  private fun watchDevices() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S || deviceCallback != null) return
    val cb =
        object : AudioDeviceCallback() {
          override fun onAudioDevicesRemoved(removed: Array<out AudioDeviceInfo>) {
            val d = device ?: return
            if (!running || removed.none { it.id == d.id }) return
            Log.w(tag, "glasses headset went away")
            usePhoneSpeaker()
            onRouteChange(Route.PHONE)
          }

          override fun onAudioDevicesAdded(added: Array<out AudioDeviceInfo>) {
            if (!running || device != null) return
            val pick = pickHeadset() ?: return
            if (!am.setCommunicationDevice(pick)) return
            device = pick
            record?.setPreferredDevice(pick)
            track?.setPreferredDevice(pick)
            Log.i(tag, "glasses headset is back")
            onRouteChange(Route.GLASSES)
          }
        }
    am.registerAudioDeviceCallback(cb, Handler(Looper.getMainLooper()))
    deviceCallback = cb
  }

  /** Android 10 and 11: the old SCO switch. */
  @Suppress("DEPRECATION")
  private fun legacyScoOn(): Boolean {
    if (!am.isBluetoothScoAvailableOffCall) return false
    am.startBluetoothSco()
    am.isBluetoothScoOn = true
    return true
  }

  @Suppress("DEPRECATION")
  private fun legacyScoOff() {
    am.stopBluetoothSco()
    am.isBluetoothScoOn = false
  }

  @SuppressLint("MissingPermission") // checked just above
  private fun startMic() {
    if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
      Log.w(tag, "no RECORD_AUDIO")
      return
    }
    val rate = LiveProtocol.MIC_RATE
    val min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
    val size = maxOf(min * 2, CHUNK_BYTES * 4)
    val r =
        try {
          AudioRecord(
              MediaRecorder.AudioSource.VOICE_COMMUNICATION,
              rate,
              AudioFormat.CHANNEL_IN_MONO,
              AudioFormat.ENCODING_PCM_16BIT,
              size,
          )
        } catch (e: Exception) {
          Log.w(tag, "AudioRecord: $e")
          return
        }
    if (r.state != AudioRecord.STATE_INITIALIZED) {
      r.release()
      return
    }
    device?.let { r.setPreferredDevice(it) }
    if (AcousticEchoCanceler.isAvailable()) aec = AcousticEchoCanceler.create(r.audioSessionId)?.apply { enabled = true }
    if (NoiseSuppressor.isAvailable()) ns = NoiseSuppressor.create(r.audioSessionId)?.apply { enabled = true }
    record = r
    r.startRecording()
    micThread =
        Thread({
              val buf = ByteArray(CHUNK_BYTES)
              var errors = 0
              while (running) {
                var got = 0
                var failed = false
                while (got < buf.size && running) {
                  val n = r.read(buf, got, buf.size - got)
                  if (n <= 0) {
                    failed = n < 0
                    break
                  }
                  got += n
                }
                if (got == buf.size && micAllowed()) onMic(buf.copyOf())
                if (failed || got == 0) {
                  // A dead recorder returns errors at once: back off instead of spinning the CPU.
                  errors++
                  if (errors >= 50) {
                    Log.w(tag, "mic keeps failing; giving up")
                    if (running) onMicFailed("The microphone stopped working. End Live and start it again.")
                    break
                  }
                  try {
                    Thread.sleep(100)
                  } catch (_: InterruptedException) {
                    break
                  }
                } else {
                  errors = 0
                }
              }
            }, "gb-live-mic")
            .apply { start() }
  }

  private fun startTrack() {
    val rate = LiveProtocol.VOICE_RATE
    val min = AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
    val t =
        AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build())
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(rate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .build())
            .setBufferSizeInBytes(maxOf(min * 4, rate)) // ~0.5 s
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
    device?.let { t.setPreferredDevice(it) }
    t.play()
    track = t
    playThread =
        Thread({
              while (running) {
                val pcm = playQueue.poll(200, TimeUnit.MILLISECONDS) ?: continue
                lastVoiceAt = System.currentTimeMillis()
                try {
                  t.write(pcm, 0, pcm.size)
                } catch (e: IllegalStateException) {
                  break
                }
                lastVoiceAt = System.currentTimeMillis()
              }
            }, "gb-live-voice")
            .apply { start() }
  }

  fun play(pcm: ByteArray) {
    if (running && pcm.isNotEmpty()) playQueue.offer(pcm)
  }

  /** Gemini was interrupted (barge-in): drop what's queued and what's in the track. */
  fun flushPlayback() {
    playQueue.clear()
    track?.let {
      try {
        it.pause()
        it.flush()
        it.play()
      } catch (e: IllegalStateException) {
        Log.w(tag, "flush: $e")
      }
    }
  }

  fun stop() {
    if (!running) return
    running = false
    deviceCallback?.let { am.unregisterAudioDeviceCallback(it) }
    deviceCallback = null
    playQueue.clear()
    micThread?.join(500)
    playThread?.join(500)
    micThread = null
    playThread = null
    try {
      record?.stop()
    } catch (_: IllegalStateException) {}
    record?.release()
    record = null
    aec?.release()
    ns?.release()
    aec = null
    ns = null
    try {
      track?.stop()
    } catch (_: IllegalStateException) {}
    track?.release()
    track = null
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
      am.clearCommunicationDevice() // the glasses or the speaker, whichever Live picked
    } else if (usedLegacySco) {
      legacyScoOff()
    }
    device = null
    usedLegacySco = false
    am.mode = AudioManager.MODE_NORMAL
  }

  companion object {
    /** 40 ms of 16 kHz mono PCM16. */
    const val CHUNK_BYTES = 1280

    /** Meta's glasses name themselves like "Ray-Ban Meta ..." or "Oakley Meta ...". */
    fun looksLikeGlasses(name: String?): Boolean {
      val n = name?.lowercase() ?: return false
      return "meta" in n || "ray-ban" in n || "rayban" in n || "oakley" in n || "glasses" in n
    }
  }
}
