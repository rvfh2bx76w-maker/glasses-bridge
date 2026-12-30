package io.local.glassesbridge

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import androidx.exifinterface.media.ExifInterface
import com.meta.wearable.dat.camera.Camera
import com.meta.wearable.dat.camera.addCamera
import com.meta.wearable.dat.camera.removeCamera
import com.meta.wearable.dat.camera.types.StreamError
import com.meta.wearable.dat.camera.types.PhotoData
import com.meta.wearable.dat.camera.types.StreamConfiguration
import com.meta.wearable.dat.camera.types.StreamState
import com.meta.wearable.dat.camera.types.VideoQuality
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.session.DeviceSession
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.speech.Speech
import com.meta.wearable.dat.speech.addSpeech
import com.meta.wearable.dat.speech.removeSpeech
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Meta glasses through the Wearables Device Access Toolkit: photos and on-glasses transcription. */
class Glasses(
    private val scope: CoroutineScope,
    private val onSpeech: (String, Boolean) -> Unit,
    private val onNote: (String) -> Unit,
) {
    private var session: DeviceSession? = null
    private var camera: Camera? = null
    private var speech: Speech? = null
    private var speechJob: Job? = null
    private var cameraJob: Job? = null
    // Speech and the camera both ask for the session; only one may create it.
    private val connecting = Mutex()

    private suspend fun session(): DeviceSession? = connecting.withLock { openSession() }

    private suspend fun openSession(): DeviceSession? {
        session?.let { if (it.state.value == DeviceSessionState.STARTED) return it }
        stop()
        var created: DeviceSession? = null
        Wearables.createSession(AutoDeviceSelector()).fold(
            onSuccess = { created = it },
            onFailure = { error, _ -> onNote("Glasses: ${error.description}") },
        )
        val s = created ?: return null
        s.start()
        val ok = withTimeoutOrNull(15_000) { s.state.first { it == DeviceSessionState.STARTED } }
        if (ok == null) {
            onNote("Glasses didn't connect. Are they on and being worn?")
            s.stop()
            return null
        }
        session = s
        return s
    }

    /** True when the glasses are now transcribing; false means use the phone's recognizer. */
    suspend fun startSpeech(): Boolean {
        if (speech != null) return true
        var granted = false
        Wearables.checkPermissionStatus(Permission.MICROPHONE).onSuccess { granted = it == PermissionStatus.Granted }
        if (!granted) return false
        val s = session() ?: return false
        var added: Speech? = null
        s.addSpeech().fold(
            onSuccess = { added = it },
            onFailure = { error, _ -> onNote("Glasses speech: ${error.description}") },
        )
        val sp = added ?: return false
        speechJob = scope.launch {
            sp.transcriptions.collect { r -> if (r != null) onSpeech(r.text, r.isFinal) }
        }
        var started = true
        sp.start().onFailure { error, _ ->
            onNote("Glasses speech: ${error.description}")
            started = false
        }
        if (!started) {
            speechJob?.cancel()
            s.removeSpeech() // or the next try fails with "already added"
            return false
        }
        speech = sp
        return true
    }

    /** Turns the glasses microphone off. */
    fun stopSpeech() {
        speechJob?.cancel()
        if (speech != null) session?.removeSpeech()
        speech = null
    }

    private fun dropCamera() {
        cameraJob?.cancel()
        camera?.stop()
        if (camera != null) session?.removeCamera()
        camera = null
    }

    /** A JPEG from the glasses camera, or null (with the reason sent to onNote). */
    suspend fun photo(): ByteArray? {
        val s = session() ?: return null
        val cam = camera ?: run {
            var added: Camera? = null
            s.addCamera(StreamConfiguration(videoQuality = VideoQuality.HIGH, frameRate = 7)).fold(
                onSuccess = { added = it },
                onFailure = { error, _ -> onNote("Glasses camera: ${error.description}") },
            )
            val c = added ?: return null
            camera = c
            cameraJob = scope.launch {
                // The glasses ended the stream (taken off, another app, a fault): build a new one next time.
                c.stream.errorStream.collect { error ->
                    onNote("Glasses camera: ${error.description}")
                    if (error == StreamError.CRITICAL_STREAM_ERROR) dropCamera()
                }
            }
            c.stream.start().onFailure { error, _ -> onNote("Glasses camera: ${error.description}") }
            c
        }
        if (withTimeoutOrNull(10_000) { cam.stream.state.first { it == StreamState.STREAMING } } == null) {
            onNote("The glasses camera didn't start.")
            dropCamera()
            return null
        }
        var data: PhotoData? = null
        cam.stream.capturePhoto().fold(
            onSuccess = { data = it },
            onFailure = { error, _ -> onNote("Glasses photo: ${error.description}") },
        )
        val got = data ?: return null
        return withContext(Dispatchers.Default) { jpeg(got) }
    }

    fun stop() {
        speechJob?.cancel()
        speech = null
        cameraJob?.cancel()
        camera?.stop()
        camera = null
        session?.stop()
        session = null
    }

    private fun jpeg(photo: PhotoData): ByteArray? {
        val bitmap = when (photo) {
            is PhotoData.Bitmap -> photo.bitmap
            is PhotoData.HEIC -> {
                val bytes = ByteArray(photo.data.remaining()).also { photo.data.duplicate().get(it) }
                val decoded = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
                val degrees = ExifInterface(ByteArrayInputStream(bytes)).rotationDegrees
                if (degrees == 0) decoded
                else Bitmap.createBitmap(
                    decoded, 0, 0, decoded.width, decoded.height,
                    Matrix().apply { postRotate(degrees.toFloat()) }, true,
                )
            }
        }
        return ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, 90, it) }.toByteArray()
    }
}
