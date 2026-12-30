package io.local.glassesbridge

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Binder
import android.os.IBinder
import android.os.PowerManager
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.RegistrationState
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Holds the live session so it keeps going with the screen off.
 *
 * Two modes. COLLECT needs no server: photos and words are logged and then
 * shared to any AI app. BRIDGE drives the existing Glasses Bridge modules
 * (List it, Make a part, Concierge) over /control.
 */
class SessionService : LifecycleService() {
    enum class Mode { COLLECT, BRIDGE }

    inner class LocalBinder : Binder() { val service get() = this@SessionService }

    /** The screen redraws from [status], [lines] and [log] when this fires. */
    var onChange: (() -> Unit)? = null
    var status = "Stopped"; private set
    val lines = ArrayDeque<String>()
    var mode: Mode? = null; private set
    var log: CaptureLog? = null; private set
    var usingGlasses = false; private set

    private lateinit var mouth: Mouth
    private lateinit var ears: PhoneEars
    private var glasses: Glasses? = null
    private var glassesEars = false
    private var link: BridgeLink? = null
    private var wantEars = false
    private var talking = false
    private var seq = 0
    private var busy = false
    private var wake: PowerManager.WakeLock? = null
    private var camera: ProcessCameraProvider? = null
    private var capture: ImageCapture? = null
    private var preview: Preview? = null
    private var surface: Preview.SurfaceProvider? = null

    override fun onCreate() {
        super.onCreate()
        mouth = Mouth(this) { on ->
            talking = on
            ears.pause(on)
        }
        ears = PhoneEars(this) { text, final -> heard(text, final) }
    }

    override fun onBind(intent: Intent): IBinder {
        super.onBind(intent)
        return LocalBinder()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        if (intent?.action == STOP) stopSession()
        return START_NOT_STICKY
    }

    private fun granted(p: String) = ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

    fun begin(newMode: Mode, host: String, wantGlasses: Boolean) {
        end()
        var types = 0
        if (granted(android.Manifest.permission.CAMERA)) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
        if (granted(android.Manifest.permission.RECORD_AUDIO)) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        if (granted(android.Manifest.permission.BLUETOOTH_CONNECT)) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
        if (types == 0) {
            note("Allow the camera and microphone first.")
            return
        }
        mode = newMode
        ContextCompat.startForegroundService(this, Intent(this, SessionService::class.java))
        ServiceCompat.startForeground(this, 1, notification(), types)
        wake = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "glassesbridge:session")
            .apply { acquire() } // released in end(); the notification has a Stop button

        usingGlasses = wantGlasses && registered()
        if (wantGlasses && !usingGlasses) note("Glasses aren't connected to Meta AI yet, so I'm using the phone.")
        if (usingGlasses) glasses = Glasses(lifecycleScope, { t, f -> if (!talking && wantEars) heard(t, f) }, ::note)
        else bindCamera()

        if (newMode == Mode.COLLECT) {
            val name = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
            log = CaptureLog(File(filesDir, "sessions/$name"), System.currentTimeMillis())
            status = "Collecting"
            listen(true)
            mouth.say("Ready. Say photo, talk about it, then next item, or done.")
        } else {
            val url = Protocol.controlUrl(host)
            if (url == null) {
                note("Enter the bridge's address first.")
                end()
                return
            }
            status = "Connecting"
            link = BridgeLink(url, ::linkUp, { why -> status = "Bridge: $why. Retrying."; changed() }, ::fromServer)
                .also { it.start() }
        }
        changed()
    }

    private fun registered() = runCatching { Wearables.registrationState.value == RegistrationState.REGISTERED }
        .getOrDefault(false)

    private fun listen(on: Boolean) {
        wantEars = on
        val g = glasses
        if (g == null) {
            ears.listen(on)
            return
        }
        if (!on) {
            ears.listen(false)
            g.stopSpeech()
            glassesEars = false
            return
        }
        if (glassesEars) return
        lifecycleScope.launch {
            glassesEars = g.startSpeech()
            if (!glassesEars && mode != null) {
                ears.useBluetoothMic(true)
                ears.listen(wantEars)
            }
        }
    }

    internal fun heard(text: String, final: Boolean) {
        if (mode == Mode.BRIDGE) {
            link?.send("speech", JSONObject().put("text", text).put("final", final).put("seq", seq)
                .put("source", if (glassesEars) "glasses" else "phone"))
            if (final) {
                seq++
                note("You: $text")
            }
            return
        }
        if (!final) return
        note("You: $text")
        when (commandFor(text)) {
            Command.PHOTO -> takePhoto()
            Command.NEXT_ITEM -> {
                log?.nextItem()
                mouth.say("Item ${log?.item}")
            }
            Command.UNDO -> mouth.say(if (log?.undoPhoto() == true) "Removed" else "No photo to remove")
            Command.DONE -> {
                listen(false)
                status = "Ready to share"
                mouth.say("Done. ${log?.photos?.size ?: 0} photos. Press share.")
            }
            null -> log?.addWords(text, System.currentTimeMillis())
        }
        changed()
    }

    fun takePhoto(tries: Int = 40) {
        if (mode == null || busy) return
        busy = true
        val g = glasses
        if (g != null) {
            lifecycleScope.launch {
                val jpeg = g.photo()
                busy = false
                if (jpeg != null) gotPhoto(jpeg) else mouth.say("No photo")
            }
            return
        }
        val cap = capture
        if (cap == null) {
            busy = false
            // The camera is still opening right after a start: try again shortly.
            if (tries > 0) lifecycleScope.launch { delay(500); takePhoto(tries - 1) }
            else note("The camera isn't ready.")
            return
        }
        val file = File.createTempFile("shot", ".jpg", cacheDir)
        cap.takePicture(
            ImageCapture.OutputFileOptions.Builder(file).build(),
            ContextCompat.getMainExecutor(this),
            object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(results: ImageCapture.OutputFileResults) {
                    busy = false
                    gotPhoto(file.readBytes())
                    file.delete()
                }

                override fun onError(e: ImageCaptureException) {
                    busy = false
                    file.delete()
                    note("Camera: ${e.message}")
                }
            },
        )
    }

    private fun gotPhoto(jpeg: ByteArray) {
        when (mode) {
            Mode.COLLECT -> {
                log?.addPhoto(jpeg, System.currentTimeMillis())
                mouth.chime("shutter")
                note("Photo ${log?.photos?.size}")
            }
            Mode.BRIDGE -> if (link?.sendPhoto(jpeg) != true) mouth.say("That photo didn't reach the server.")
            null -> Unit
        }
    }

    /** A button on screen: same names the server takes as `cmd`. */
    fun command(name: String) {
        if (mode == Mode.BRIDGE) {
            // "next item" only means something while collecting; the bridge does one job at a time.
            if (name == "photo") takePhoto() else if (name != "next") link?.send("cmd", JSONObject().put("name", name))
            return
        }
        when (name) {
            "photo" -> takePhoto()
            "next" -> heard("next item", true)
            "done" -> heard("done", true)
        }
    }

    private fun linkUp() {
        status = "Connected"
        link?.send("hello", JSONObject()
            .put("app", "glasses-bridge-android")
            .put("version", "0.1.0")
            .put("capabilities", JSONObject().put("inputs", false)
                .put("speech", if (usingGlasses) "glasses" else "phone")
                .put("voice_invocation", false).put("tts", true))
            .put("features", org.json.JSONArray(listOf("welcome", "say"))))
        link?.send("cmd", JSONObject().put("name", "wake"))
        changed()
    }

    private fun fromServer(type: String, p: JSONObject) {
        when (type) {
            "say" -> {
                val text = p.optString("text")
                note(text)
                mouth.say(text, p.optBoolean("interrupt", true))
            }
            "chime" -> mouth.chime(p.optString("name", "ok"))
            "listen" -> listen(p.optString("mode", "off") != "off")
            "capture" -> if (p.optString("action") == "photo") takePhoto()
            "state" -> {
                status = listOf(p.optString("module_title"), p.optString("phase"), "${p.optInt("photos")} photos")
                    .filter { it.isNotBlank() && it != "null" }.joinToString(" · ")
                changed()
            }
            "notify" -> note("${p.optString("title")}: ${p.optString("body")}")
        }
    }

    private fun bindCamera() {
        if (!granted(android.Manifest.permission.CAMERA)) return
        val future = ProcessCameraProvider.getInstance(this)
        future.addListener({
            if (mode == null || glasses != null) return@addListener
            runCatching {
                val provider = future.get()
                val cap = ImageCapture.Builder().build()
                val pre = Preview.Builder().build().also { it.surfaceProvider = surface }
                provider.unbindAll()
                provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, pre, cap)
                camera = provider
                capture = cap
                preview = pre
            }.onFailure { note("No camera: ${it.message}") }
        }, ContextCompat.getMainExecutor(this))
    }

    fun showPreview(provider: Preview.SurfaceProvider?) {
        surface = provider
        preview?.surfaceProvider = provider
    }

    fun note(line: String) {
        if (line.isBlank()) return
        lines.addFirst(line)
        while (lines.size > 30) lines.removeLast()
        changed()
    }

    private fun changed() { onChange?.invoke() }

    /** Releases mic, camera and links. The captured log stays so it can still be shared. */
    private fun end() {
        mode = null
        link?.close()
        link = null
        wantEars = false
        ears.release()
        glasses?.stop()
        glasses = null
        glassesEars = false
        camera?.unbindAll()
        camera = null
        capture = null
        preview = null
        busy = false
        wake?.let { if (it.isHeld) it.release() }
        wake = null
    }

    fun stopSession() {
        end()
        status = "Stopped"
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        changed()
    }

    private fun notification(): Notification {
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "Live session", NotificationManager.IMPORTANCE_LOW),
        )
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(
            this, 1, Intent(this, SessionService::class.java).setAction(STOP), PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.icon)
            .setContentTitle("Glasses Bridge is listening")
            .setContentIntent(open)
            .addAction(0, "Stop", stop)
            .setOngoing(true)
            .build()
    }

    override fun onDestroy() {
        end()
        mouth.release()
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "session"
        private const val STOP = "io.local.glassesbridge.STOP"
    }
}
