package com.mikebever.glassesbridge.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SetupChecklistTest {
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

  private fun item(items: List<SetupItem>, c: Check) = items.first { it.check == c }

  @Test
  fun everythingOkMeansNothingMissing() {
    val items = SetupChecklist.evaluate(allGood)
    assertEquals(Check.entries.size, items.size)
    assertTrue(SetupChecklist.missing(items).isEmpty())
  }

  @Test
  fun freshPhoneAsksForBluetoothAndMetaAiFirst() {
    val items =
        SetupChecklist.evaluate(
            allGood.copy(
                bluetoothGranted = false,
                metaAiInstalled = false,
                registration = Registration.NOT_STARTED,
                glassesConnected = false,
                glassesCamera = Tri.UNKNOWN,
                glassesMic = Tri.UNKNOWN,
            ))
    assertEquals(Fix.ALLOW_BLUETOOTH, item(items, Check.BLUETOOTH).fix)
    assertEquals(Fix.INSTALL_META_AI, item(items, Check.META_AI_APP).fix)
    // later steps wait for the earlier ones instead of offering a button that can't work
    assertEquals(Fix.NONE, item(items, Check.REGISTERED).fix)
    assertEquals(Fix.NONE, item(items, Check.GLASSES).fix)
    assertEquals(Fix.NONE, item(items, Check.GLASSES_CAMERA).fix)
  }

  @Test
  fun notRegisteredOffersConnect() {
    val items = SetupChecklist.evaluate(allGood.copy(registration = Registration.AVAILABLE, devMode = false))
    assertEquals(Fix.REGISTER, item(items, Check.REGISTERED).fix)
  }

  @Test
  fun deniedGlassesCameraOffersAllowOnce() {
    val items = SetupChecklist.evaluate(allGood.copy(glassesCamera = Tri.NO))
    assertEquals(Fix.ALLOW_GLASSES_CAMERA, item(items, Check.GLASSES_CAMERA).fix)
    assertEquals(1, SetupChecklist.blocking(items).size)
  }

  @Test
  fun optionalItemsDoNotBlock() {
    val items = SetupChecklist.evaluate(allGood.copy(notificationsGranted = false, glassesMic = Tri.NO))
    assertEquals(2, SetupChecklist.missing(items).size)
    assertTrue(SetupChecklist.blocking(items).isEmpty())
  }

  @Test
  fun serverProblemsSayWhatToDo() {
    val down = SetupChecklist.evaluate(allGood.copy(server = ServerReach.UNREACHABLE, serverDetail = "timeout"))
    assertEquals(Fix.OPEN_TAILSCALE, item(down, Check.SERVER).fix)
    assertTrue(item(down, Check.SERVER).detail.contains("timeout"))
    val noTs = SetupChecklist.evaluate(allGood.copy(server = ServerReach.UNREACHABLE, tailscaleInstalled = false))
    assertEquals("Get Tailscale", item(noTs, Check.SERVER).fixLabel)
    val refused = SetupChecklist.evaluate(allGood.copy(server = ServerReach.NOT_ALLOWED))
    assertEquals(Fix.RETRY_SERVER, item(refused, Check.SERVER).fix)
  }
}
