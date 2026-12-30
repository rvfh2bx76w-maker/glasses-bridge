package io.local.glassesbridge

import android.Manifest.permission.BLUETOOTH_CONNECT
import android.Manifest.permission.CAMERA
import android.Manifest.permission.POST_NOTIFICATIONS
import android.Manifest.permission.RECORD_AUDIO
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import androidx.camera.view.PreviewView
import androidx.core.content.FileProvider
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.Permission
import java.io.File

class MainActivity : ComponentActivity() {
    private var service: SessionService? = null
    private var startWhenBound = false
    private lateinit var status: TextView
    private lateinit var feed: TextView
    private lateinit var preview: PreviewView
    private lateinit var host: EditText
    private lateinit var task: EditText
    private lateinit var useGlasses: CheckBox
    private val prefs by lazy { getSharedPreferences("settings", MODE_PRIVATE) }

    private val phonePermissions = registerForActivityResult(RequestMultiplePermissions()) {
        initGlasses()
        if (startWhenBound) start(SessionService.Mode.COLLECT)
        startWhenBound = false
    }
    private val glassesCamera = registerForActivityResult(Wearables.RequestPermissionContract()) { }
    private val glassesMic = registerForActivityResult(Wearables.RequestPermissionContract()) { }

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            val s = (binder as SessionService.LocalBinder).service
            service = s
            s.onChange = ::render
            s.showPreview(preview.surfaceProvider)
            render()
        }

        override fun onServiceDisconnected(name: ComponentName) { service = null }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(screen())
        // Opened from the assistant button or headset: start listening straight away.
        startWhenBound = savedInstanceState == null &&
            (intent.action == Intent.ACTION_ASSIST || intent.action == Intent.ACTION_VOICE_COMMAND)
        bindService(Intent(this, SessionService::class.java), connection, BIND_AUTO_CREATE)
        askPermissions()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val assist = intent.action == Intent.ACTION_ASSIST || intent.action == Intent.ACTION_VOICE_COMMAND
        if (assist && service?.mode == null) start(SessionService.Mode.COLLECT)
    }

    override fun onDestroy() {
        service?.onChange = null
        service?.showPreview(null)
        unbindService(connection)
        super.onDestroy()
    }

    private fun askPermissions() {
        val wanted = mutableListOf(CAMERA, RECORD_AUDIO, BLUETOOTH_CONNECT)
        if (Build.VERSION.SDK_INT >= 33) wanted += POST_NOTIFICATIONS
        phonePermissions.launch(wanted.toTypedArray())
    }

    private fun initGlasses() {
        if (checkSelfPermission(BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) return
        Wearables.initialize(this).onFailure { error, _ -> toast("Glasses: ${error.description}") }
    }

    private fun start(mode: SessionService.Mode) {
        prefs.edit().putString("host", host.text.toString()).putString("task", task.text.toString())
            .putBoolean("glasses", useGlasses.isChecked).apply()
        service?.begin(mode, host.text.toString(), useGlasses.isChecked)
    }

    private fun share() {
        // The running capture, or else the newest one saved (the app may have been restarted).
        val dir = service?.log?.takeIf { !it.isEmpty }?.dir
            ?: File(filesDir, "sessions").listFiles()?.filter { File(it, "transcript.txt").exists() }?.maxByOrNull { it.name }
        if (dir == null) {
            toast("Nothing captured yet")
            return
        }
        val transcript = File(dir, "transcript.txt")
        val photos = dir.listFiles { f -> f.extension == "jpg" }.orEmpty().sortedBy { it.name }
        val text = "${task.text}\n\n${transcript.readText()}"
        val uris = ArrayList((photos + transcript).map {
            FileProvider.getUriForFile(this, "$packageName.files", it)
        })
        // Some AI apps drop the text when files are attached, so it's on the clipboard too.
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Glasses Bridge", text))
        val send = Intent(Intent.ACTION_SEND_MULTIPLE)
            .setType("*/*")
            .putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
            .putExtra(Intent.EXTRA_TEXT, text)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        send.clipData = ClipData.newUri(contentResolver, "capture", uris.first())
            .apply { uris.drop(1).forEach { addItem(ClipData.Item(it)) } }
        startActivity(Intent.createChooser(send, "Send to an AI"))
    }

    private fun render() {
        val s = service ?: return
        status.text = s.status + if (s.mode != null) (if (s.usingGlasses) "  (glasses)" else "  (phone)") else ""
        feed.text = s.lines.joinToString("\n")
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    private fun screen(): ScrollView {
        val pad = (resources.displayMetrics.density * 16).toInt()
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 3, pad, pad)
        }
        fun row(vararg buttons: Pair<String, () -> Unit>) = column.addView(LinearLayout(this).apply {
            buttons.forEach { (label, action) ->
                addView(Button(context).apply { text = label; setOnClickListener { action() } },
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            }
        })
        status = TextView(this).apply { textSize = 20f; text = "Stopped" }
        column.addView(status)
        preview = PreviewView(this).apply { implementationMode = PreviewView.ImplementationMode.COMPATIBLE }
        column.addView(preview, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, pad * 16))
        row("Collect for an AI" to { start(SessionService.Mode.COLLECT) },
            "Run my apps" to { start(SessionService.Mode.BRIDGE) })
        row("Photo" to { service?.command("photo") }, "Next item" to { service?.command("next") },
            "Done" to { service?.command("done") })
        row("Share to AI" to ::share, "Stop" to { service?.stopSession() })
        feed = TextView(this).apply { textSize = 15f; setPadding(0, pad / 2, 0, pad) }
        column.addView(feed)

        column.addView(TextView(this).apply { text = "What the AI should do with a capture" })
        task = EditText(this).apply {
            setText(prefs.getString("task", "Use the photos and what I said together. " +
                "For each item, fill out an eBay listing: title, condition, description, item specifics and a price. " +
                "Don't invent anything; list what you still need from me."))
        }
        column.addView(task)
        column.addView(TextView(this).apply { text = "Bridge address for Run my apps (needs Tailscale on this phone)" })
        host = EditText(this).apply { setText(prefs.getString("host", "")); hint = "evo-x1.your-tailnet.ts.net"; setSingleLine() }
        column.addView(host)
        useGlasses = CheckBox(this).apply { text = "Use Meta glasses"; isChecked = prefs.getBoolean("glasses", false) }
        column.addView(useGlasses)
        row("Connect glasses" to {
            runCatching { Wearables.startRegistration(this) }.onFailure { toast("Glasses: ${it.message}") }
            Unit
        })
        row("Allow glasses camera" to { glassesCamera.launch(Permission.CAMERA) },
            "Allow glasses mic" to { glassesMic.launch(Permission.MICROPHONE) })
        return ScrollView(this).apply { addView(column) }
    }
}
