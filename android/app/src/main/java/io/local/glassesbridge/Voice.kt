package io.local.glassesbridge

import android.content.Context
import android.content.Intent
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.AudioManager.STREAM_MUSIC
import android.media.ToneGenerator
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener

/** Speech out. Tells the ears to pause while it talks so it doesn't hear itself. */
class Mouth(context: Context, private val onTalking: (Boolean) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private var ready = false
    private var pending = 0
    private var held: String? = null
    private val tones = runCatching { ToneGenerator(STREAM_MUSIC, 80) }.getOrNull()
    private lateinit var tts: TextToSpeech

    init {
        tts = TextToSpeech(context) { status ->
            ready = status == TextToSpeech.SUCCESS
            if (ready) held?.let { say(it) }
            held = null
        }
        tts.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) = Unit
            override fun onDone(id: String?) = finished()
            @Deprecated("Deprecated in Java")
            override fun onError(id: String?) = finished()
            override fun onStop(id: String?, interrupted: Boolean) = finished()
        })
    }

    private fun finished() {
        main.post {
            pending = (pending - 1).coerceAtLeast(0)
            if (pending == 0) onTalking(false)
        }
    }

    fun say(text: String, interrupt: Boolean = true) {
        if (text.isBlank()) return
        if (!ready) { held = text; return }
        val mode = if (interrupt) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
        pending++
        onTalking(true)
        if (tts.speak(text, mode, null, "u${System.nanoTime()}") != TextToSpeech.SUCCESS) finished()
    }

    fun chime(name: String) {
        val tone = when (name) {
            "shutter" -> ToneGenerator.TONE_PROP_BEEP
            "error" -> ToneGenerator.TONE_PROP_NACK
            "done", "ok" -> ToneGenerator.TONE_PROP_ACK
            else -> ToneGenerator.TONE_PROP_BEEP2
        }
        tones?.startTone(tone, 150)
    }

    fun release() {
        tts.shutdown()
        tones?.release()
    }
}

/**
 * Continuous listening with Android's recognizer (on-device when the phone has it).
 * Used with the phone mic, or the glasses mic over Bluetooth when Meta's own
 * on-glasses transcription isn't available.
 */
class PhoneEars(private val context: Context, private val onSpeech: (String, Boolean) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private val audio = context.getSystemService(AudioManager::class.java)
    private var recognizer: SpeechRecognizer? = null
    private var wanted = false
    private var paused = false
    private var running = false
    // Set when the on-device recognizer has no language pack; then the phone's default one is used.
    private var onDeviceFailed = false

    val available get() = SpeechRecognizer.isRecognitionAvailable(context)

    fun listen(on: Boolean) {
        wanted = on
        update()
    }

    fun pause(p: Boolean) {
        paused = p
        update()
    }

    /** Routes the mic to a Bluetooth headset (the glasses) if one is connected. */
    fun useBluetoothMic(on: Boolean) {
        runCatching {
            if (on) {
                audio.availableCommunicationDevices
                    .firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
                    ?.let { audio.setCommunicationDevice(it) }
            } else {
                audio.clearCommunicationDevice()
            }
        }
    }

    private fun update() {
        val should = wanted && !paused && available
        if (should && !running) start()
        if (!should && running) {
            running = false
            recognizer?.cancel()
        }
    }

    private val retry = Runnable { update() }

    private fun start() {
        val r = recognizer ?: (
            if (!onDeviceFailed && SpeechRecognizer.isOnDeviceRecognitionAvailable(context))
                SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
            else SpeechRecognizer.createSpeechRecognizer(context)
            ).also { it.setRecognitionListener(listener); recognizer = it }
        running = true
        r.startListening(
            Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true),
        )
    }

    private fun again(delayMs: Long) {
        running = false
        main.removeCallbacks(retry)
        main.postDelayed(retry, delayMs)
    }

    private val listener = object : RecognitionListener {
        private fun text(b: Bundle?) =
            b?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty()

        override fun onPartialResults(partialResults: Bundle?) {
            text(partialResults).takeIf { it.isNotBlank() && running }?.let { onSpeech(it, false) }
        }

        override fun onResults(results: Bundle?) {
            val t = text(results)
            again(150)
            if (t.isNotBlank()) onSpeech(t, true)
        }

        override fun onError(error: Int) {
            val noLanguage = error == SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE ||
                error == SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED
            if (noLanguage && !onDeviceFailed) {
                onDeviceFailed = true
                recognizer?.destroy()
                recognizer = null
                again(150)
                return
            }
            // Silence and "no match" are normal between sentences; back off on real errors.
            val quiet = error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT
            if (running) again(if (quiet) 150 else 1500)
        }

        override fun onReadyForSpeech(params: Bundle?) = Unit
        override fun onBeginningOfSpeech() = Unit
        override fun onRmsChanged(rmsdB: Float) = Unit
        override fun onBufferReceived(buffer: ByteArray?) = Unit
        override fun onEndOfSpeech() = Unit
        override fun onEvent(eventType: Int, params: Bundle?) = Unit
    }

    fun release() {
        wanted = false
        main.removeCallbacks(retry)
        recognizer?.destroy()
        recognizer = null
        running = false
        useBluetoothMic(false)
    }
}
