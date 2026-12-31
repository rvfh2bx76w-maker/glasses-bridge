package com.mikebever.glassesbridge.video

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.media.Image
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import com.mikebever.glassesbridge.core.Hevc
import com.mikebever.glassesbridge.core.JpegSizing
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

/**
 * Decodes the glasses' HEVC stream on the phone and hands out one JPEG still about every
 * [intervalMs] for Gemini Live (long side <= 768 px, quality ~70). The same HEVC goes to the
 * server untouched, so Read screen keeps working while Live is on.
 */
class LiveFrameGrabber(
    private val intervalMs: Long = 1_000,
    private val onJpeg: (ByteArray) -> Unit,
) {
  private val tag = "GB.Grabber"
  private val thread = HandlerThread("gb-live-frames").apply { start() }
  private val handler = Handler(thread.looper)
  private var codec: MediaCodec? = null
  private val params = HashMap<Int, ByteArray>()
  private var lastEmit = 0L
  @Volatile private var closed = false
  private val queued = java.util.concurrent.atomic.AtomicInteger(0)
  @Volatile private var needKeyframe = false

  /** Feed one access unit (Annex-B) as DAT delivered it. Cheap; work happens on the grabber thread. */
  fun feed(accessUnit: ByteArray, ptsUs: Long, width: Int, height: Int) {
    if (closed) return
    // Every frame must be decoded in order (pictures reference each other). If the phone falls
    // behind, skip ahead to the next keyframe instead of piling up late frames.
    if (queued.get() > MAX_QUEUED) {
      needKeyframe = true
      return
    }
    queued.incrementAndGet()
    handler.post {
      try {
        decode(accessUnit, ptsUs, width, height)
      } catch (e: Exception) {
        Log.w(tag, "decode failed, waiting for next keyframe: $e")
        release()
      } finally {
        queued.decrementAndGet()
      }
    }
  }

  private fun decode(au: ByteArray, ptsUs: Long, width: Int, height: Int) {
    val nals = Hevc.splitAnnexB(au)
    var key = false
    var slice = false
    for (n in nals) {
      val t = Hevc.nalType(n)
      if (Hevc.isParameterSet(t)) params[t] = n
      if (Hevc.isIrap(t)) key = true
      if (t in 0..31) slice = true
    }
    if (!slice) return
    if (needKeyframe) {
      if (!key) return
      needKeyframe = false
    }
    var c = codec
    if (c == null) {
      if (!key) return
      val vps = params[Hevc.NAL_VPS] ?: return
      val sps = params[Hevc.NAL_SPS] ?: return
      val pps = params[Hevc.NAL_PPS] ?: return
      val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_HEVC, width, height)
      format.setByteBuffer("csd-0", ByteBuffer.wrap(Hevc.annexB(listOf(vps, sps, pps))))
      format.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
      c = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_HEVC)
      c.configure(format, null, null, 0)
      c.start()
      codec = c
    }
    val inIndex = c.dequeueInputBuffer(20_000)
    if (inIndex >= 0) {
      val buf = c.getInputBuffer(inIndex) ?: return
      buf.clear()
      if (au.size > buf.capacity()) {
        c.queueInputBuffer(inIndex, 0, 0, ptsUs, 0)
        return
      }
      buf.put(au)
      c.queueInputBuffer(inIndex, 0, au.size, ptsUs, 0)
    }
    drain(c)
  }

  private fun drain(c: MediaCodec) {
    val info = MediaCodec.BufferInfo()
    while (true) {
      val out = c.dequeueOutputBuffer(info, 0)
      if (out < 0) return // try again later / format or buffers changed
      val now = System.currentTimeMillis()
      if (now - lastEmit >= intervalMs) {
        val jpeg = c.getOutputImage(out)?.use { toJpeg(it) }
        if (jpeg != null) {
          lastEmit = now
          onJpeg(jpeg)
        }
      }
      c.releaseOutputBuffer(out, false)
    }
  }

  private fun toJpeg(image: Image): ByteArray? {
    if (image.format != ImageFormat.YUV_420_888) return null
    val crop = image.cropRect
    val w = crop.width() and 1.inv()
    val h = crop.height() and 1.inv()
    if (w <= 0 || h <= 0) return null
    val nv21 = toNv21(image, crop, w, h)
    val full = ByteArrayOutputStream(w * h / 4)
    YuvImage(nv21, ImageFormat.NV21, w, h, null).compressToJpeg(Rect(0, 0, w, h), 90, full)
    val (tw, th) = JpegSizing.fit(w, h)
    if (tw == w && th == h) {
      // Already small enough: re-encode at Live quality.
      val bmp = BitmapFactory.decodeByteArray(full.toByteArray(), 0, full.size()) ?: return null
      return compress(bmp)
    }
    val bmp = BitmapFactory.decodeByteArray(full.toByteArray(), 0, full.size()) ?: return null
    val scaled = Bitmap.createScaledBitmap(bmp, tw, th, true)
    if (scaled !== bmp) bmp.recycle()
    return compress(scaled)
  }

  private fun compress(bmp: Bitmap): ByteArray {
    val out = ByteArrayOutputStream(64 * 1024)
    bmp.compress(Bitmap.CompressFormat.JPEG, JpegSizing.LIVE_QUALITY, out)
    bmp.recycle()
    return out.toByteArray()
  }

  private fun toNv21(image: Image, crop: Rect, w: Int, h: Int): ByteArray {
    val out = ByteArray(w * h * 3 / 2)
    val y = image.planes[0]
    val yBuf = y.buffer
    var p = 0
    for (row in 0 until h) {
      val base = (crop.top + row) * y.rowStride + crop.left * y.pixelStride
      if (y.pixelStride == 1) {
        yBuf.position(base)
        yBuf.get(out, p, w)
        p += w
      } else {
        for (col in 0 until w) out[p++] = yBuf.get(base + col * y.pixelStride)
      }
    }
    val u = image.planes[1]
    val v = image.planes[2]
    val uBuf = u.buffer
    val vBuf = v.buffer
    for (row in 0 until h / 2) {
      val uBase = (crop.top / 2 + row) * u.rowStride + (crop.left / 2) * u.pixelStride
      val vBase = (crop.top / 2 + row) * v.rowStride + (crop.left / 2) * v.pixelStride
      for (col in 0 until w / 2) {
        out[p++] = vBuf.get(vBase + col * v.pixelStride)
        out[p++] = uBuf.get(uBase + col * u.pixelStride)
      }
    }
    return out
  }

  private fun release() {
    try {
      codec?.stop()
    } catch (_: Exception) {}
    try {
      codec?.release()
    } catch (_: Exception) {}
    codec = null
  }

  companion object {
    private const val MAX_QUEUED = 30
  }

  fun close() {
    closed = true
    handler.post {
      release()
      thread.quitSafely()
    }
  }
}
