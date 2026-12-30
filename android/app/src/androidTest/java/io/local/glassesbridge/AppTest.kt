package io.local.glassesbridge

import android.accessibilityservice.AccessibilityService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.graphics.Bitmap
import android.net.Uri
import android.os.IBinder
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.ScrollView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.rule.GrantPermissionRule
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.mockdevice.MockDeviceKit
import com.meta.wearable.dat.mockdevice.api.GlassesModel
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class AppTest {
    @get:Rule
    val permissions: GrantPermissionRule = GrantPermissionRule.grant(
        android.Manifest.permission.CAMERA,
        android.Manifest.permission.RECORD_AUDIO,
        android.Manifest.permission.BLUETOOTH_CONNECT,
        android.Manifest.permission.POST_NOTIFICATIONS,
    )

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext

    private fun View.findViewWithText(label: String): Button? = when {
        this is Button && text.toString().equals(label, true) -> this
        this is ViewGroup -> (0 until childCount).firstNotNullOfOrNull { getChildAt(it).findViewWithText(label) }
        else -> null
    }

    private fun shot(name: String) {
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        val dir = File(context.getExternalFilesDir(null), "shots").apply { mkdirs() }
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    @Test fun opensAndCollectsOnThePhone() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            Thread.sleep(3000)
            scenario.onActivity { activity ->
                activity.window.decorView.findViewWithText("Collect for an AI")!!.performClick()
            }
            Thread.sleep(5000)
            scenario.onActivity { it.window.decorView.findViewWithText("Photo")!!.performClick() }
            Thread.sleep(5000)
            shot("collect")
            val photos = File(context.filesDir, "sessions").walk().filter { it.extension == "jpg" }.toList()
            assertTrue("the phone camera saved no photo", photos.isNotEmpty())
            // Pictures of the rest of the screen and the share sheet, for the docs.
            scenario.onActivity {
                val root = it.findViewById<ViewGroup>(android.R.id.content).getChildAt(0) as ScrollView
                root.fullScroll(View.FOCUS_DOWN)
            }
            Thread.sleep(1000)
            shot("settings")
            scenario.onActivity { it.window.decorView.findViewWithText("Share to AI")!!.performClick() }
            Thread.sleep(3000)
            shot("share")
            instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)
            Thread.sleep(1500)
            // Let go of the camera so the next test can use it.
            scenario.onActivity { it.window.decorView.findViewWithText("Stop")!!.performClick() }
        }
    }

    /** Meta's simulated glasses: the real SDK path for connecting and taking a photo. */
    @Test fun takesAPhotoWithSimulatedGlasses() = runBlocking {
        val kit = MockDeviceKit.getInstance(context)
        kit.enable()
        try {
            val device = kit.pairGlasses(GlassesModel.RAYBAN_META).getOrThrow()
            device.powerOn(); device.unfold(); device.don()
            val still = File(context.cacheDir, "still.png")
            Bitmap.createBitmap(540, 960, Bitmap.Config.ARGB_8888).apply { eraseColor(0xFF336699.toInt()) }
                .let { b -> still.outputStream().use { b.compress(Bitmap.CompressFormat.PNG, 100, it) } }
            device.services.camera.setCapturedImage(Uri.fromFile(still))
            device.services.camera.setCameraFeed(com.meta.wearable.dat.mockdevice.api.camera.CameraFacing.BACK)
            delay(2000)
            val notes = mutableListOf<String>()
            val jpeg = withContext(Dispatchers.Main) {
                Glasses(CoroutineScope(Dispatchers.Main), { _, _ -> }, { notes += it }).let { g ->
                    g.photo().also { g.stop() }
                }
            }
            assertNotNull("no photo: $notes", jpeg)
        } finally {
            kit.disable()
        }
    }

    /** The real bridge server code (server/conductor.py) on the CI host, with a stand-in for List It. */
    @Test fun listsAnItemThroughTheBridge() {
        var service: SessionService? = null
        val connection = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                service = (binder as SessionService.LocalBinder).service
            }
            override fun onServiceDisconnected(name: ComponentName) = Unit
        }
        ActivityScenario.launch(MainActivity::class.java).use {
            context.bindService(Intent(context, SessionService::class.java), connection, Context.BIND_AUTO_CREATE)
            waitFor("the service") { service != null }
            val s = service!!
            fun main(block: () -> Unit) = instrumentation.runOnMainSync(block)
            fun heard(line: String) = s.lines.any { line in it }
            main { s.begin(SessionService.Mode.BRIDGE, "ws://10.0.2.2:8797", false) }
            waitFor("the greeting: ${s.lines} ${s.status}") { heard("list it") }
            main { s.heard("list it", true) }
            waitFor("capture: ${s.status}") { "capture" in s.status }
            for (n in 1..3) {
                main { s.takePhoto() }
                waitFor({ "photo $n: ${s.status} ${s.lines}" }) { "$n photos" in s.status }
            }
            main { s.heard("done", true) }
            waitFor("describe: ${s.status}") { "describe" in s.status }
            main { s.heard("a blue desk lamp, used, works fine, that's it", true) }
            waitFor("the readback: ${s.lines}") { heard("Stand-in draft with 3 photos") }
            shot("bridge")
            main { s.stopSession() }
            context.unbindService(connection)
        }
    }

    private fun waitFor(what: String, ready: () -> Boolean) = waitFor({ what }, ready)

    /** [what] is read only on failure, so it shows the state at the time of the timeout. */
    private fun waitFor(what: () -> String, ready: () -> Boolean) {
        val end = System.currentTimeMillis() + 30_000
        while (!ready()) {
            if (System.currentTimeMillis() > end) throw AssertionError("Timed out waiting for ${what()}")
            Thread.sleep(200)
        }
    }
}
