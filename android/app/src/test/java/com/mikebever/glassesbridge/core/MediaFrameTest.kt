package com.mikebever.glassesbridge.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaFrameTest {
  @Test
  fun headerIsKindFlagsAndBigEndianPts() {
    val f = MediaFrame.encode(MediaFrame.KIND_HEVC, true, 0x0102030405060708L, byteArrayOf(9, 9))
    assertArrayEquals(byteArrayOf(1, 1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 9), f)
  }

  @Test
  fun roundTripsHeader() {
    val f = MediaFrame.encode(MediaFrame.KIND_JPEG, false, 123_456_789L, ByteArray(5))
    val h = MediaFrame.header(f)!!
    assertEquals(3, h.kind)
    assertEquals(false, h.keyframe)
    assertEquals(123_456_789L, h.ptsUs)
    assertEquals(5, h.payloadSize)
  }

  @Test
  fun lengthPrefixesNals() {
    val out = Hevc.lengthPrefixed(listOf(byteArrayOf(0x40, 1), byteArrayOf(0x26)))
    assertArrayEquals(byteArrayOf(0, 0, 0, 2, 0x40, 1, 0, 0, 0, 1, 0x26), out)
  }

  @Test
  fun splitsThreeAndFourByteStartCodes() {
    val au = byteArrayOf(0, 0, 0, 1, 0x40, 1, 2, 0, 0, 1, 0x42, 1, 0, 0, 0, 1, 0x26, 1, 7)
    val nals = Hevc.splitAnnexB(au)
    assertEquals(3, nals.size)
    assertEquals(Hevc.NAL_VPS, Hevc.nalType(nals[0]))
    assertArrayEquals(byteArrayOf(0x40, 1, 2), nals[0])
    assertEquals(Hevc.NAL_SPS, Hevc.nalType(nals[1]))
    assertEquals(19, Hevc.nalType(nals[2])) // IDR_W_RADL
    assertTrue(Hevc.isIrap(19))
  }

  private val vps = byteArrayOf(0x40, 1, 0x0c)
  private val sps = byteArrayOf(0x42, 1, 1)
  private val pps = byteArrayOf(0x44, 1, (0xc1).toByte())
  private val idr = byteArrayOf(0x26, 1, 0xaf.toByte())
  private val trail = byteArrayOf(0x02, 1, 0xd0.toByte())

  @Test
  fun packerWaitsForKeyframeThenSendsParamsBeforeEachKeyframe() {
    val p = HevcPacker()
    assertTrue(p.pack(Hevc.annexB(listOf(trail)), 1).frames.isEmpty())
    assertTrue(p.pack(Hevc.annexB(listOf(vps, sps, pps)), 2).frames.isEmpty()) // config only
    val key = p.pack(Hevc.annexB(listOf(idr)), 3)
    assertEquals(2, key.frames.size)
    assertTrue(key.keyframe)
    val params = MediaFrame.header(key.frames[0])!!
    assertEquals(MediaFrame.KIND_PARAMS, params.kind)
    assertEquals(3 * (4 + 3), params.payloadSize)
    val pic = MediaFrame.header(key.frames[1])!!
    assertEquals(MediaFrame.KIND_HEVC, pic.kind)
    assertTrue(pic.keyframe)
    val next = p.pack(Hevc.annexB(listOf(trail)), 4)
    assertEquals(1, next.frames.size)
    assertEquals(false, MediaFrame.header(next.frames[0])!!.keyframe)
  }

  @Test
  fun packerResyncDropsUntilNextKeyframe() {
    val p = HevcPacker()
    p.pack(Hevc.annexB(listOf(vps, sps, pps, idr)), 1)
    p.resync()
    assertTrue(p.pack(Hevc.annexB(listOf(trail)), 2).frames.isEmpty())
    assertEquals(2, p.pack(Hevc.annexB(listOf(idr)), 3).frames.size)
  }
}
