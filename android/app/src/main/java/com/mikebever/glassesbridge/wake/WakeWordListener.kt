package com.mikebever.glassesbridge.wake

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import androidx.core.content.ContextCompat
import com.mikebever.glassesbridge.core.QuestionRecorder
import com.mikebever.glassesbridge.core.WakeFeatures
import com.mikebever.glassesbridge.core.WakeNets
import com.mikebever.glassesbridge.core.WakeTrigger

/**
 * Listens for the wake word on the phone's own microphone (never the glasses' headset mic, so
 * "Hey Meta" and the glasses' own voice features keep working), then records the question that
 * follows. Audio stays on the phone until a question has been heard.
 */
class WakeWordListener(
    context: Context,
    private val nets: WakeNets,
    threshold: Float,
    /** Checked every chunk: false while Live runs or the phone is speaking. */
    private val allowed: () -> Boolean,
    private val onWake: () -> Unit,
    /** The question's audio, or null when nothing was said after the wake word. */
    private val onQuestion: (ShortArray?) -> Unit,
    private val onFailed: (String) -> Unit,
) {
  private val tag = "GB.Wake"
  private val ctx = context.applicationContext
  private val features = WakeFeatures(nets)
  private val trigger = WakeTrigger(threshold)
  @Volatile private var running = false
  private var thread: Thread? = null
  private var record: AudioRecord? = null

  val listening: Boolean
    get() = running

  @SuppressLint("MissingPermission") // checked just below
  fun start(): Boolean {
    if (running) return true
    if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return false
    val min = AudioRecord.getMinBufferSize(WakeFeatures.RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
    val r =
        try {
          AudioRecord(
              MediaRecorder.AudioSource.VOICE_RECOGNITION,
              WakeFeatures.RATE,
              AudioFormat.CHANNEL_IN_MONO,
              AudioFormat.ENCODING_PCM_16BIT,
              maxOf(min * 2, WakeFeatures.CHUNK * 2 * 4),
          )
        } catch (e: Exception) {
          Log.w(tag, "AudioRecord: $e")
          return false
        }
    if (r.state != AudioRecord.STATE_INITIALIZED) {
      r.release()
      return false
    }
    // The phone's own mic, even while the glasses are a Bluetooth headset.
    ctx.getSystemService(AudioManager::class.java)
        .getDevices(AudioManager.GET_DEVICES_INPUTS)
        .firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_MIC }
        ?.let { r.setPreferredDevice(it) }
    record = r
    running = true
    r.startRecording()
    thread = Thread({ loop(r) }, "gb-wake").apply { start() }
    Log.i(tag, "listening")
    return true
  }

  private fun loop(r: AudioRecord) {
    val chunk = ShortArray(WakeFeatures.CHUNK)
    var question: QuestionRecorder? = null
    var errors = 0
    while (running) {
      var got = 0
      while (got < chunk.size && running) {
        val n = r.read(chunk, got, chunk.size - got)
        if (n <= 0) {
          errors++
          break
        }
        got += n
      }
      if (got < chunk.size) {
        if (errors >= 50) {
          if (running) onFailed("The phone mic stopped working, so the wake word is off.")
          break
        }
        try {
          Thread.sleep(100)
        } catch (_: InterruptedException) {
          break
        }
        continue
      }
      errors = 0
      val q = question
      if (q != null) {
        if (q.push(chunk)) {
          question = null
          features.reset()
          onQuestion(if (q.spoke) q.samples() else null)
        }
        continue
      }
      if (!allowed()) continue
      val score =
          try {
            features.push(chunk)
          } catch (e: Exception) {
            Log.w(tag, "wake model: $e")
            if (running) onFailed("The wake word model failed: ${e.message}")
            break
          }
      if (trigger.check(score)) {
        Log.i(tag, "wake word (score ${"%.2f".format(score)})")
        question = QuestionRecorder()
        onWake()
      }
    }
  }

  fun stop() {
    if (!running) return
    running = false
    // Stop the recording first, so a blocked read returns; free the models only once the loop is done.
    try {
      record?.stop()
    } catch (_: IllegalStateException) {}
    val t = thread
    t?.join(2000)
    thread = null
    record?.release()
    record = null
    if (t?.isAlive == true) Log.w(tag, "wake loop still running; models left open") else nets.close()
  }
}
