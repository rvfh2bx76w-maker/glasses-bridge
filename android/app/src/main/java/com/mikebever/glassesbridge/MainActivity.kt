package com.mikebever.glassesbridge

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.Permission
import com.mikebever.glassesbridge.core.AiHub
import com.mikebever.glassesbridge.core.Fix
import com.mikebever.glassesbridge.core.MetaAiWords
import com.mikebever.glassesbridge.core.ServerUrl
import com.mikebever.glassesbridge.glasses.Dat
import com.mikebever.glassesbridge.net.ServerProbe
import com.mikebever.glassesbridge.service.Bridge
import com.mikebever.glassesbridge.service.BridgeEngine
import com.mikebever.glassesbridge.service.BridgeService
import com.mikebever.glassesbridge.service.Prefs
import com.mikebever.glassesbridge.ui.AppRoot
import com.mikebever.glassesbridge.ui.PhoneChecks
import com.mikebever.glassesbridge.ui.UiActions
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
  private lateinit var prefs: Prefs
  private val phone = MutableStateFlow(PhoneChecks())

  private val androidPermissions =
      registerForActivityResult(RequestMultiplePermissions()) {
        Dat.init(this)
        refresh()
      }

  // Meta AI's own permission prompt for the glasses camera / microphone.
  private val glassesPermission =
      registerForActivityResult(Wearables.RequestPermissionContract()) { result ->
        result.onFailure { error, _ ->
          Log.w("GB.Main", "glasses permission error: $error: ${error.description}")
          Bridge.error(MetaAiWords.permission(error.toString(), error.description))
        }
        refresh()
      }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    enableEdgeToEdge()
    prefs = Prefs(this)
    handleMetaIntent(intent)
    setContent {
      AppRoot(
          phone = phone,
          prefs = prefs,
          actions =
              object : UiActions {
                override fun tile(id: String) = onTile(id)

                override fun fix(fix: Fix) = onFix(fix)

                override fun cmd(name: String) = BridgeService.send(this@MainActivity, BridgeEngine.ACTION_CMD, name)

                override fun saveSettings(url: String, token: String?, handsFree: Boolean): String? = onSave(url, token, handsFree)

                override fun startService() = BridgeService.send(this@MainActivity)

                override fun stopService() = BridgeService.stop(this@MainActivity)

                override fun restartGlasses() =
                    BridgeService.send(this@MainActivity, BridgeEngine.ACTION_RESTART_GLASSES)

                override fun refresh() = this@MainActivity.refresh()

                override fun openApp(pkg: String) = this@MainActivity.openApp(pkg)

                override fun aiAction(action: String, arg: String?) = BridgeService.send(this@MainActivity, action, arg)
              },
      )
    }
  }

  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    handleMetaIntent(intent)
  }

  override fun onStart() {
    super.onStart()
    Bridge.uiVisible = true
  }

  override fun onResume() {
    super.onResume()
    refresh()
    // Once Bluetooth is allowed the bridge runs by itself; nothing to press.
    if (Dat.bluetoothGranted(this) && !Bridge.state.value.running) BridgeService.send(this)
  }

  override fun onStop() {
    Bridge.uiVisible = false
    super.onStop()
  }

  /** Meta AI can open us to continue a registration it started. */
  private fun handleMetaIntent(intent: Intent?) {
    if (intent == null || !Dat.init(this)) return
    try {
      Wearables.handleIntent(intent) { request -> request.continueRegistration(this) }
    } catch (e: Exception) {
      Log.w("GB.Main", "handleIntent: $e")
    }
  }

  private fun granted(p: String) = ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

  private fun refresh() {
    Dat.init(this)
    val aiPkgs =
        listOf(
            AiHub.ANTIGRAVITY.pkg,
            AiHub.GEMINI.pkg,
            AiHub.CLAUDE.pkg,
            AiHub.CLAUDE_DUET.pkg,
            AiHub.REMOTE_DESKTOP.pkg,
        ).filter { Dat.installed(this, it) }.toSet()
    phone.value =
        PhoneChecks(
            bluetooth = Dat.bluetoothGranted(this),
            microphone = granted(Manifest.permission.RECORD_AUDIO),
            notifications = Build.VERSION.SDK_INT < 33 || granted(Manifest.permission.POST_NOTIFICATIONS),
            metaAi = Dat.metaAiInstalled(this),
            tailscale = Dat.installed(this, TAILSCALE),
            installedApps = aiPkgs,
            stamp = System.nanoTime(),
        )
    if (Bridge.state.value.running) {
      BridgeService.send(this, BridgeEngine.ACTION_REFRESH)
    } else {
      lifecycleScope.launch {
        Dat.refreshPermissions()
        ServerProbe.check(prefs)
      }
    }
  }

  private fun onTile(id: String) {
    when (id) {
      TILE_LIVE -> BridgeService.send(this, BridgeEngine.ACTION_LIVE_TOGGLE)
      TILE_READ -> BridgeService.send(this, BridgeEngine.ACTION_READ_SCREEN)
      else -> BridgeService.send(this, BridgeEngine.ACTION_MODULE, id)
    }
  }

  /** Asks for an Android permission once; after a refusal, opens the app's settings instead. */
  private fun askOnce(vararg permissions: String) {
    val missing = permissions.filter { !granted(it) }
    if (missing.isEmpty()) return refresh()
    val askedBefore = missing.all { prefs.asked(it) }
    val canAsk = missing.any { shouldShowRequestPermissionRationale(it) } || !askedBefore
    if (canAsk) {
      missing.forEach { prefs.markAsked(it) }
      androidPermissions.launch(missing.toTypedArray())
    } else {
      open(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))
      Bridge.error("Android won't ask again. Allow it in the app settings that just opened.")
    }
  }

  private fun onFix(fix: Fix) {
    when (fix) {
      Fix.NONE -> Unit
      Fix.ALLOW_BLUETOOTH ->
          if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) askOnce(Manifest.permission.BLUETOOTH_CONNECT) else refresh()
      Fix.ALLOW_MICROPHONE -> askOnce(Manifest.permission.RECORD_AUDIO)
      Fix.ALLOW_NOTIFICATIONS ->
          if (Build.VERSION.SDK_INT >= 33) askOnce(Manifest.permission.POST_NOTIFICATIONS) else refresh()
      Fix.INSTALL_META_AI -> openStore(Dat.META_AI_PACKAGE)
      Fix.OPEN_META_AI -> openApp(Dat.META_AI_PACKAGE)
      Fix.REGISTER -> {
        if (!Dat.init(this)) return askOnce(Manifest.permission.BLUETOOTH_CONNECT)
        Wearables.startRegistration(this)
      }
      Fix.ALLOW_GLASSES_CAMERA -> requestGlasses(Permission.CAMERA)
      Fix.ALLOW_GLASSES_MIC -> requestGlasses(Permission.MICROPHONE)
      Fix.OPEN_TAILSCALE -> if (Dat.installed(this, TAILSCALE)) openApp(TAILSCALE) else openStore(TAILSCALE)
      Fix.RETRY_SERVER -> refresh()
      Fix.ALLOW_PHOTOS ->
          askOnce(if (Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_IMAGES else Manifest.permission.READ_EXTERNAL_STORAGE)
    }
  }

  /** Checks first; Meta AI's prompt only opens when the permission isn't already granted. */
  private fun requestGlasses(p: Permission) {
    if (!Dat.init(this)) return
    lifecycleScope.launch {
      if (Dat.permission(p) == com.mikebever.glassesbridge.core.Tri.YES) {
        refresh()
      } else {
        try {
          glassesPermission.launch(p)
        } catch (e: ActivityNotFoundException) {
          Bridge.error("Meta AI isn't installed.")
        }
      }
    }
  }

  private fun onSave(url: String, token: String?, handsFree: Boolean): String? {
    val normalized = ServerUrl.normalize(url) ?: return "That isn't a server address. Example: ${ServerUrl.DEFAULT}"
    prefs.serverUrl = normalized
    if (token != null) prefs.token = token
    prefs.handsFree = handsFree
    if (Bridge.state.value.running) BridgeService.send(this, BridgeEngine.ACTION_SETTINGS)
    else lifecycleScope.launch { ServerProbe.check(prefs) }
    return null
  }

  private fun openApp(pkg: String) {
    val launch = packageManager.getLaunchIntentForPackage(pkg)
    if (launch == null) openStore(pkg) else open(launch)
  }

  private fun openStore(pkg: String) {
    try {
      startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=$pkg")))
    } catch (_: ActivityNotFoundException) {
      open(Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=$pkg")))
    }
  }

  private fun open(i: Intent) {
    try {
      startActivity(i)
    } catch (_: ActivityNotFoundException) {
      Bridge.error("No app on this phone can open that.")
    }
  }

  companion object {
    const val TILE_LIVE = "live"
    const val TILE_READ = "read-screen"
    const val TAILSCALE = "com.tailscale.ipn"
  }
}
