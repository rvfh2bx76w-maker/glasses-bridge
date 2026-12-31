package com.mikebever.glassesbridge.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import java.util.Locale
import java.util.UUID

/**
 * The phone's own voice and tones in the glasses. While anything here plays, [busy] is true so the
 * app never treats its own prompts as the user talking (a lesson from the iOS build).
 */
class Speaker(context: Context) {
  private val tag = "GB.Speaker"
  private val pending = ArrayList<Pair<String, Boolean>>()
  private val active = HashSet<String>()
  @Volatile private var quietUntil = 0L
  @Volatile private var ready = false
  private var tones: ToneGenerator? = null
  private var tonesStream = -1

  /** During Live the voice goes out the call path (headset link) instead of media. */
  @Volatile
  var commMode = false
    set(v) {
      field = v
      applyAttributes()
    }

  private val tts: TextToSpeech =
      TextToSpeech(context.applicationContext) { status ->
        if (status == TextToSpeech.SUCCESS) {
          onReady()
        } else {
          Log.w(tag, "TTS init failed: $status")
        }
      }

  private fun onReady() {
    val queued: List<Pair<String, Boolean>>
    synchronized(this) {
      ready = true
      try {
        tts.language = Locale.getDefault()
      } catch (_: Exception) {}
      applyAttributes()
      tts.setOnUtteranceProgressListener(
          object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String) {}

            override fun onDone(utteranceId: String) = finished(utteranceId)

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String) = finished(utteranceId)

            override fun onError(utteranceId: String, errorCode: Int) = finished(utteranceId)

            override fun onStop(utteranceId: String, interrupted: Boolean) = finished(utteranceId)
          })
      queued = pending.toList()
      pending.clear()
    }
    queued.forEach { say(it.first, it.second) }
  }

  private fun applyAttributes() {
    if (!ready) return
    val usage = if (commMode) AudioAttributes.USAGE_VOICE_COMMUNICATION else AudioAttributes.USAGE_ASSISTANT
    tts.setAudioAttributes(
        AudioAttributes.Builder().setUsage(usage).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
  }

  private fun finished(id: String) {
    synchronized(this) {
      if (active.remove(id) && active.isEmpty()) quietUntil = System.currentTimeMillis() + ECHO_TAIL_MS
    }
  }

  /** True while a prompt plays and for a short tail after, when the mic still hears it. */
  fun busy(): Boolean {
    synchronized(this) {
      if (active.isNotEmpty() && System.currentTimeMillis() - lastSayAt > 60_000) active.clear() // safety net
      return active.isNotEmpty() || System.currentTimeMillis() < quietUntil
    }
  }

  private var lastSayAt = 0L

  fun say(text: String, interrupt: Boolean = true) {
    val t = text.trim()
    if (t.isEmpty()) return
    synchronized(this) {
      if (!ready) {
        pending += t to interrupt
        return
      }
      val id = UUID.randomUUID().toString()
      if (interrupt) active.clear()
      active += id
      lastSayAt = System.currentTimeMillis()
      val mode = if (interrupt) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
      if (tts.speak(t, mode, Bundle(), id) != TextToSpeech.SUCCESS) active.remove(id)
    }
  }

  fun stopSpeaking() {
    synchronized(this) {
      if (ready) tts.stop()
      active.clear()
    }
  }

  /** The conductor's tones: wake, start, listen, shutter, done, ok, attention, error, end, sleep. */
  fun chime(name: String) {
    val (tone, ms) =
        when (name) {
          "wake" -> ToneGenerator.TONE_PROP_BEEP2 to 200
          "start", "done", "ok" -> ToneGenerator.TONE_PROP_ACK to 200
          "listen" -> ToneGenerator.TONE_PROP_BEEP to 150
          "shutter" -> ToneGenerator.TONE_PROP_PROMPT to 120
          "attention" -> ToneGenerator.TONE_CDMA_ALERT_CALL_GUARD to 300
          "error" -> ToneGenerator.TONE_PROP_NACK to 300
          "end", "sleep" -> ToneGenerator.TONE_PROP_BEEP2 to 150
          else -> ToneGenerator.TONE_PROP_BEEP to 150
        }
    try {
      val stream = if (commMode) AudioManager.STREAM_VOICE_CALL else AudioManager.STREAM_MUSIC
      val gen =
          synchronized(this) {
            if (tones == null || tonesStream != stream) {
              tones?.release()
              tones = ToneGenerator(stream, 80)
              tonesStream = stream
            }
            quietUntil = maxOf(quietUntil, System.currentTimeMillis() + ms + ECHO_TAIL_MS)
            tones
          }
      gen?.startTone(tone, ms)
    } catch (e: RuntimeException) {
      Log.w(tag, "tone failed: $e")
    }
  }

  fun shutdown() {
    synchronized(this) {
      try {
        tts.stop()
        tts.shutdown()
      } catch (_: Exception) {}
      tones?.release()
      tones = null
      ready = false
    }
  }

  companion object {
    const val ECHO_TAIL_MS = 700L
  }
}
