package com.mikebever.glassesbridge.core

import com.mikebever.glassesbridge.audio.LiveAudio
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GlassesNameTest {
  @Test
  fun picksTheGlassesOverOtherHeadsets() {
    assertTrue(LiveAudio.looksLikeGlasses("Ray-Ban Meta 1A2B"))
    assertTrue(LiveAudio.looksLikeGlasses("Oakley Meta HSTN"))
    assertFalse(LiveAudio.looksLikeGlasses("Galaxy Buds2 Pro"))
    assertFalse(LiveAudio.looksLikeGlasses("Honda HFT"))
    assertFalse(LiveAudio.looksLikeGlasses(null))
  }
}
