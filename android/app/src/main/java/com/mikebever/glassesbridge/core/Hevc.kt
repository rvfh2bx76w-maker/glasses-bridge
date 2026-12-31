package com.mikebever.glassesbridge.core

/** HEVC helpers: DAT hands us Annex-B access units; the server wants 4-byte length-prefixed NALs. */
object Hevc {
  const val NAL_VPS = 32
  const val NAL_SPS = 33
  const val NAL_PPS = 34

  /** Splits an Annex-B buffer (00 00 01 or 00 00 00 01 start codes) into NAL units without start codes. */
  fun splitAnnexB(data: ByteArray, length: Int = data.size): List<ByteArray> {
    val starts = ArrayList<IntArray>() // [startCodeOffset, nalOffset]
    var i = 0
    while (i + 2 < length) {
      if (data[i].toInt() == 0 && data[i + 1].toInt() == 0) {
        if (data[i + 2].toInt() == 1) {
          val sc = if (i > 0 && data[i - 1].toInt() == 0) i - 1 else i
          starts.add(intArrayOf(sc, i + 3))
          i += 3
          continue
        }
      }
      i++
    }
    if (starts.isEmpty()) return if (length > 0) listOf(data.copyOf(length)) else emptyList()
    val out = ArrayList<ByteArray>(starts.size)
    for (k in starts.indices) {
      val begin = starts[k][1]
      var end = if (k + 1 < starts.size) starts[k + 1][0] else length
      // trailing zero bytes belong to the next start code, not this NAL
      while (end > begin && k + 1 < starts.size && data[end - 1].toInt() == 0) end--
      if (end > begin) out.add(data.copyOfRange(begin, end))
    }
    return out
  }

  fun nalType(nal: ByteArray): Int = if (nal.isEmpty()) -1 else (nal[0].toInt() shr 1) and 0x3F

  fun isParameterSet(type: Int): Boolean = type == NAL_VPS || type == NAL_SPS || type == NAL_PPS

  /** IRAP pictures (BLA, IDR, CRA) are the places a decoder can start. */
  fun isIrap(type: Int): Boolean = type in 16..21

  fun lengthPrefixed(nals: List<ByteArray>): ByteArray {
    val total = nals.sumOf { 4 + it.size }
    val out = ByteArray(total)
    var p = 0
    for (n in nals) {
      val len = n.size
      out[p] = (len ushr 24).toByte()
      out[p + 1] = (len ushr 16).toByte()
      out[p + 2] = (len ushr 8).toByte()
      out[p + 3] = len.toByte()
      System.arraycopy(n, 0, out, p + 4, len)
      p += 4 + len
    }
    return out
  }

  fun annexB(nals: List<ByteArray>): ByteArray {
    val total = nals.sumOf { 4 + it.size }
    val out = ByteArray(total)
    var p = 0
    for (n in nals) {
      out[p + 3] = 1
      System.arraycopy(n, 0, out, p + 4, n.size)
      p += 4 + n.size
    }
    return out
  }
}

/**
 * Turns DAT access units into `/glasses` frames: parameter sets (kind 2) before every keyframe,
 * then the picture (kind 1). Nothing goes out until a keyframe with known parameter sets.
 */
class HevcPacker {
  private val params = LinkedHashMap<Int, ByteArray>()
  private var started = false

  /** Parameter sets seen so far, in VPS, SPS, PPS order, or null until all three arrived. */
  fun parameterSets(): List<ByteArray>? {
    val v = params[Hevc.NAL_VPS] ?: return null
    val s = params[Hevc.NAL_SPS] ?: return null
    val p = params[Hevc.NAL_PPS] ?: return null
    return listOf(v, s, p)
  }

  class Packed(val frames: List<ByteArray>, val keyframe: Boolean)

  @Synchronized
  fun pack(accessUnit: ByteArray, ptsUs: Long, length: Int = accessUnit.size): Packed {
    val nals = Hevc.splitAnnexB(accessUnit, length)
    val picture = ArrayList<ByteArray>(nals.size)
    var key = false
    var hasSlice = false
    for (n in nals) {
      val t = Hevc.nalType(n)
      if (Hevc.isParameterSet(t)) {
        params[t] = n
      } else {
        if (Hevc.isIrap(t)) key = true
        if (t in 0..31) hasSlice = true
        picture.add(n)
      }
    }
    if (!hasSlice) return Packed(emptyList(), false)
    val sets = parameterSets()
    if (!started) {
      if (!key || sets == null) return Packed(emptyList(), false)
      started = true
    }
    val out = ArrayList<ByteArray>(2)
    if (key && sets != null) {
      out.add(MediaFrame.encode(MediaFrame.KIND_PARAMS, true, ptsUs, Hevc.lengthPrefixed(sets)))
    }
    out.add(MediaFrame.encode(MediaFrame.KIND_HEVC, key, ptsUs, Hevc.lengthPrefixed(picture)))
    return Packed(out, key)
  }

  /** After dropped frames: wait for the next keyframe before sending pictures again. */
  @Synchronized
  fun resync() {
    started = false
  }

  @Synchronized
  fun reset() {
    params.clear()
    started = false
  }
}
