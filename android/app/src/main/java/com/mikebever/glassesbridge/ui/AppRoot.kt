package com.mikebever.glassesbridge.ui

import androidx.activity.compose.BackHandler
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mikebever.glassesbridge.core.Fix
import com.mikebever.glassesbridge.core.HomeInputs
import com.mikebever.glassesbridge.core.ServerLink
import com.mikebever.glassesbridge.core.SetupChecklist
import com.mikebever.glassesbridge.core.SetupInputs
import com.mikebever.glassesbridge.core.SetupItem
import com.mikebever.glassesbridge.core.Tri
import com.mikebever.glassesbridge.service.Bridge
import com.mikebever.glassesbridge.service.LinkStatus
import com.mikebever.glassesbridge.service.Prefs
import com.mikebever.glassesbridge.service.UiState
import kotlinx.coroutines.flow.StateFlow

/** Android-side facts the checklist needs; refreshed every time the app comes to the front. */
data class PhoneChecks(
    val bluetooth: Boolean = false,
    val microphone: Boolean = false,
    val notifications: Boolean = false,
    val metaAi: Boolean = false,
    val tailscale: Boolean = true,
    val stamp: Long = 0,
)

interface UiActions {
  fun tile(id: String)

  fun fix(fix: Fix)

  fun cmd(name: String)

  /** Returns an error to show, or null when saved. Null token = keep the saved one. */
  fun saveSettings(url: String, token: String?, handsFree: Boolean): String?

  fun startService()

  fun stopService()

  fun restartGlasses()

  fun refresh()
}

fun checklist(s: UiState, p: PhoneChecks): List<SetupItem> =
    SetupChecklist.evaluate(
        SetupInputs(
            bluetoothGranted = p.bluetooth,
            metaAiInstalled = p.metaAi,
            registration = s.glasses.registration,
            devMode = s.glasses.devMode,
            glassesConnected = s.glasses.connected,
            glassesCamera = s.glasses.camera,
            glassesMic = if (s.glasses.speech) Tri.YES else s.glasses.mic,
            phoneMicGranted = p.microphone,
            notificationsGranted = p.notifications,
            server = s.server.reach,
            serverDetail = s.server.detail,
            tailscaleInstalled = p.tailscale,
        ))

fun homeInputs(s: UiState, p: PhoneChecks): HomeInputs =
    HomeInputs(
        running = s.running,
        control = s.control.toLink(),
        media = s.media.toLink(),
        glassesConnected = s.glasses.connected,
        glassesBattery = s.glasses.battery,
        phoneMicGranted = p.microphone,
        tailscaleInstalled = p.tailscale,
    )

private fun LinkStatus.toLink(): ServerLink =
    when (this) {
      LinkStatus.OFF -> ServerLink.OFF
      LinkStatus.CONNECTING -> ServerLink.CONNECTING
      LinkStatus.UP -> ServerLink.UP
      LinkStatus.DOWN -> ServerLink.DOWN
    }

@Composable
fun AppRoot(phone: StateFlow<PhoneChecks>, prefs: Prefs, actions: UiActions) {
  val state by Bridge.state.collectAsStateWithLifecycle()
  val checks by phone.collectAsStateWithLifecycle()
  var showSetup by rememberSaveable { mutableStateOf(false) }
  // One checklist for both screens: the main screen's counts and pills come from the same rows.
  val items = checklist(state, checks)
  val home = homeInputs(state, checks)
  GlassesTheme {
    if (showSetup) {
      BackHandler { showSetup = false }
      SetupScreen(state, items, prefs, actions, onBack = { showSetup = false })
    } else {
      MainScreen(state, items, home, actions, onOpenSetup = { showSetup = true })
    }
  }
}
