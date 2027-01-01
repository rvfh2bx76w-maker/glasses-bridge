package com.mikebever.glassesbridge.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShotsTest {
  @Test
  fun onlyCameraAndScreenshotFolders() {
    assertEquals("photo", Shots.kind("DCIM/Camera/"))
    assertEquals("screenshot", Shots.kind("Pictures/Screenshots/"))
    assertEquals("screenshot", Shots.kind("DCIM/Screenshots"))
    assertNull(Shots.kind("Download/"))
    assertNull(Shots.kind("Pictures/WhatsApp/"))
    assertNull(Shots.kind(null))
  }

  @Test
  fun onlyNewOnesOnceAndOnlyWhenOn() {
    assertTrue(Shots.wanted(1000, 900, 5, emptySet(), "DCIM/Camera/"))
    assertFalse(Shots.wanted(800, 900, 5, emptySet(), "DCIM/Camera/")) // taken before it was turned on
    assertFalse(Shots.wanted(1000, 900, 5, setOf(5L), "DCIM/Camera/")) // sent already
    assertFalse(Shots.wanted(1000, 0, 5, emptySet(), "DCIM/Camera/")) // never turned on
    assertFalse(Shots.wanted(1000, 900, 5, emptySet(), "Download/"))
  }
}
