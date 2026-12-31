package com.mikebever.glassesbridge.core

/**
 * Binary frames on the `/glasses` socket (docs/PROTOCOL.md):
 * `[kind u8][flags u8][pts µs, i64 big-endian][payload]`.
 * The same layout carries kind 3 (JPEG) photos on `/control`.
 */
object MediaFrame {
  const val KIND_HEVC = 1
  const val KIND_PARAMS = 2
  const val KIND_JPEG = 3
  const val FLAG_KEYFRAME = 1
  const val HEADER_SIZE = 10

  fun encode(kind: Int, keyframe: Boolean, ptsUs: Long, payload: ByteArray): ByteArray {
    val out = ByteArray(HEADER_SIZE + payload.size)
    out[0] = kind.toByte()
    out[1] = (if (keyframe) FLAG_KEYFRAME else 0).toByte()
    for (i in 0 until 8) out[2 + i] = (ptsUs ushr (56 - 8 * i)).toByte()
    System.arraycopy(payload, 0, out, HEADER_SIZE, payload.size)
    return out
  }

  data class Header(val kind: Int, val keyframe: Boolean, val ptsUs: Long, val payloadSize: Int)

  fun header(frame: ByteArray): Header? {
    if (frame.size < HEADER_SIZE) return null
    var pts = 0L
    for (i in 0 until 8) pts = (pts shl 8) or (frame[2 + i].toLong() and 0xFF)
    return Header(
        kind = frame[0].toInt() and 0xFF,
        keyframe = (frame[1].toInt() and FLAG_KEYFRAME) != 0,
        ptsUs = pts,
        payloadSize = frame.size - HEADER_SIZE,
    )
  }
}
