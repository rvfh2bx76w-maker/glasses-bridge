package io.local.glassesbridge

import android.graphics.Bitmap
import android.net.Uri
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

    private fun shot(name: String) {
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        val dir = File(context.getExternalFilesDir(null), "shots").apply { mkdirs() }
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    @Test fun opensAndCollectsOnThePhone() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            Thread.sleep(3000)
            scenario.onActivity { activity ->
                fun find(v: android.view.View, label: String): android.widget.Button? = when {
                    v is android.widget.Button && v.text.toString().equals(label, true) -> v
                    v is android.view.ViewGroup -> (0 until v.childCount).firstNotNullOfOrNull { find(v.getChildAt(it), label) }
                    else -> null
                }
                find(activity.window.decorView, "Collect for an AI")!!.performClick()
            }
            Thread.sleep(5000)
            shot("collect")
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
}
