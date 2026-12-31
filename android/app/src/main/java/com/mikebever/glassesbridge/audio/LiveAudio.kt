package com.mikebever.glassesbridge.audio

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.Build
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
    return route
  }

  private suspend fun routeToHeadset(): Route {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
      val candidates = am.availableCommunicationDevices
      val pick =
          candidates.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
              ?: candidates.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLE_HEADSET }
      if (pick == null) {
        Log.w(tag, "no headset device; using the phone")
        return Route.PHONE
      }
      if (!am.setCommunicationDevice(pick)) {
        Log.w(tag, "setCommunicationDevice refused")
        return Route.PHONE
      }
      device = pick
      // The headset link takes a moment to come up.
      repeat(30) {
        if (am.communicationDevice?.id == pick.id) return Route.GLASSES
        delay(100)
      }
      return Route.GLASSES
    }
    if (!legacyScoOn()) return Route.PHONE
    usedLegacySco = true
    delay(1_500)
    return Route.GLASSES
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
              while (running) {
                var got = 0
                while (got < buf.size && running) {
                  val n = r.read(buf, got, buf.size - got)
                  if (n <= 0) break
                  got += n
                }
                if (got == buf.size && micAllowed()) onMic(buf.copyOf())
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
      if (device != null) am.clearCommunicationDevice()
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
  }
}
