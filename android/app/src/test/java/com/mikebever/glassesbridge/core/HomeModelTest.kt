package com.mikebever.glassesbridge.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HomeModelTest {
  private val allGood =
      SetupInputs(
          bluetoothGranted = true,
          metaAiInstalled = true,
          registration = Registration.REGISTERED,
          devMode = true,
          glassesConnected = true,
          glassesCamera = Tri.YES,
          glassesMic = Tri.YES,
          phoneMicGranted = true,
          notificationsGranted = true,
          server = ServerReach.OK,
      )

  /** The device check: Meta AI installed but not signed in, no glasses, Tailscale off. */
  private val deviceCheck =
      allGood.copy(
          registration = Registration.UNAVAILABLE,
          devMode = false,
          glassesConnected = false,
          glassesCamera = Tri.UNKNOWN,
          glassesMic = Tri.UNKNOWN,
          server = ServerReach.UNREACHABLE,
      )

  private val home =
      HomeInputs(
          running = true,
          control = ServerLink.UP,
          media = ServerLink.UP,
          glassesConnected = true,
          phoneMicGranted = true,
      )

  @Test
  fun summaryCountsEveryRowSetupShows() {
    val items = SetupChecklist.evaluate(deviceCheck)
    val summary = HomeModel.summary(items)
    assertEquals(items.count { !it.ok }, summary.missing)
    assertEquals(items.count { !it.ok && it.required }, summary.blocking)
    // Registered, glasses, glasses camera, glasses mic, server.
    assertEquals(5, summary.missing)
    assertEquals(4, summary.blocking)
    assertEquals("5 to fix (4 needed)", summary.headline)
    assertEquals(Check.REGISTERED, summary.first?.check)
  }

  @Test
  fun summaryWording() {
    assertEquals("Everything is ready.", HomeModel.summary(SetupChecklist.evaluate(allGood)).headline)
    assertTrue(HomeModel.summary(SetupChecklist.evaluate(allGood)).ready)
    assertNull(HomeModel.summary(SetupChecklist.evaluate(allGood)).first)
    val onlyOptional = SetupChecklist.evaluate(allGood.copy(notificationsGranted = false))
    assertEquals("1 to fix (optional)", HomeModel.summary(onlyOptional).headline)
    val onlyRequired = SetupChecklist.evaluate(allGood.copy(phoneMicGranted = false))
    assertEquals("1 to fix", HomeModel.summary(onlyRequired).headline)
  }

  @Test
  fun metaAiPillAgreesWithSetupWhenInstalledButNotSignedIn() {
    val items = SetupChecklist.evaluate(deviceCheck)
    assertTrue(items.first { it.check == Check.META_AI_APP }.ok)
    val pill = HomeModel.metaAiPill(items, Registration.UNAVAILABLE)
    assertEquals("Not connected", pill.value)
    assertFalse(pill.value.contains("install", ignoreCase = true))
  }

  @Test
  fun metaAiPillStates() {
    fun pill(i: SetupInputs) = HomeModel.metaAiPill(SetupChecklist.evaluate(i), i.registration).value
    assertEquals("Ready", pill(allGood))
    assertEquals("Not installed", pill(allGood.copy(metaAiInstalled = false, registration = Registration.UNAVAILABLE)))
    assertEquals("Needs Bluetooth", pill(allGood.copy(bluetoothGranted = false, registration = Registration.NOT_STARTED)))
    assertEquals("Connecting", pill(allGood.copy(registration = Registration.REGISTERING)))
  }

  @Test
  fun tilesExplainWhyTheyCantStart() {
    val offline = home.copy(control = ServerLink.DOWN, media = ServerLink.DOWN)
    for (t in Tile.entries) {
      val g = HomeModel.gate(t, offline)
      assertFalse(g.ready)
      assertEquals("Can't reach EVO-X1. Turn on Tailscale.", g.reason)
    }
    assertEquals(
        "Can't reach EVO-X1. Install Tailscale.",
        HomeModel.gate(Tile.LIST_IT, offline.copy(tailscaleInstalled = false)).reason,
    )
    assertEquals("Connecting to EVO-X1...", HomeModel.gate(Tile.READ, home.copy(media = ServerLink.CONNECTING)).reason)
    assertEquals("Glasses Bridge is stopped. Tap Start.", HomeModel.gate(Tile.LIVE, home.copy(running = false)).reason)
  }

  @Test
  fun tilesNeedTheRightThings() {
    for (t in Tile.entries) assertTrue(HomeModel.gate(t, home).ready)
    val noGlasses = home.copy(glassesConnected = false)
    assertTrue(HomeModel.gate(Tile.LIVE, noGlasses).ready) // Live falls back to the phone's audio.
    assertTrue(HomeModel.gate(Tile.READ, noGlasses).reason.startsWith("Glasses aren't connected"))
    assertTrue(HomeModel.gate(Tile.MAKE_A_PART, noGlasses).reason.startsWith("Glasses aren't connected"))
    assertEquals("Needs the microphone. Allow it in Setup.", HomeModel.gate(Tile.LIVE, home.copy(phoneMicGranted = false)).reason)
    // Read screen uses the media link; the modules use the control link.
    assertFalse(HomeModel.gate(Tile.READ, home.copy(media = ServerLink.DOWN)).ready)
    assertTrue(HomeModel.gate(Tile.LIST_IT, home.copy(media = ServerLink.DOWN)).ready)
  }

  @Test
  fun pillsFromHomeInputs() {
    val items = SetupChecklist.evaluate(allGood)
    val pills = HomeModel.pills(items, home.copy(glassesBattery = 80), Registration.REGISTERED)
    assertEquals(listOf("Glasses", "Server", "Meta AI"), pills.map { it.label })
    assertEquals("Connected · 80%", pills[0].value)
    assertEquals(Level.GOOD, pills[1].level)
    assertEquals("Stopped", HomeModel.pills(items, home.copy(running = false), Registration.REGISTERED)[1].value)
  }
}

class MetaAiWordsTest {
  @Test
  fun unspecifiedRegistrationFailureBecomesPlainWords() {
    val words = MetaAiWords.registration("UNKNOWN", "Registration process failed for an unspecified reason")
    assertEquals(MetaAiWords.NOT_READY, words)
    assertFalse(words.contains("unspecified"))
  }

  @Test
  fun registrationCases() {
    assertTrue(MetaAiWords.registration("NETWORK_ERROR").contains("internet"))
    assertTrue(MetaAiWords.registration("USER_CANCELLED").contains("cancelled"))
    assertTrue(MetaAiWords.registration("META_AI_NOT_INSTALLED").startsWith("Meta AI isn't installed"))
    assertEquals(MetaAiWords.NOT_READY, MetaAiWords.registration("", ""))
  }

  @Test
  fun permissionCases() {
    assertTrue(MetaAiWords.permission("NOT_REGISTERED").startsWith("Connect to Meta AI first"))
    assertTrue(MetaAiWords.permission("PERMISSION_DENIED").contains("wasn't allowed"))
    assertFalse(MetaAiWords.permission("INTERNAL", "Something odd").contains("odd"))
  }
}

class ErrorGateTest {
  @Test
  fun dismissedMessageStaysQuietThenReturns() {
    val g = ErrorGate(quietMs = 1_000)
    assertTrue(g.allow("x", 0))
    g.dismiss("x", 0)
    assertFalse(g.allow("x", 500))
    assertTrue(g.allow("y", 500))
    assertTrue(g.allow("x", 1_000))
  }
}
