package com.mikebever.glassesbridge.capture

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import androidx.core.content.ContextCompat
import com.mikebever.glassesbridge.core.Shots
import com.mikebever.glassesbridge.service.Prefs
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Sends new phone photos and screenshots to EVO-X1's List It inbox, but only those taken after
 * "Send new photos to List It" was turned on, and only from the camera and screenshot folders.
 * Watches the phone's photo library, and checks again every minute until everything is sent.
 */
class ShotSync(
    context: Context,
    private val prefs: Prefs,
    private val scope: CoroutineScope,
    /** Sends one picture; returns the saved file name, or null to try again later. */
    private val upload: (bytes: ByteArray, kind: String, takenMs: Long) -> String?,
    private val onState: (sent: Int, waiting: Int, last: String, note: String) -> Unit,
) {
  private val tag = "GB.Shots"
  private val ctx = context.applicationContext
  private var observer: ContentObserver? = null
  private var loop: Job? = null
  @Volatile private var kick = false
  private val maxBytes = 35 * 1024 * 1024

  fun permission(): String =
      if (Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_IMAGES else Manifest.permission.READ_EXTERNAL_STORAGE

  fun allowed(): Boolean = ContextCompat.checkSelfPermission(ctx, permission()) == PackageManager.PERMISSION_GRANTED

  fun start() {
    if (observer == null) {
      observer =
          object : ContentObserver(Handler(Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean) {
              kick = true
            }
          }
      ctx.contentResolver.registerContentObserver(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, true, observer!!)
    }
    if (loop?.isActive == true) return
    loop =
        scope.launch(Dispatchers.IO) {
          var waited = 0
          while (isActive) {
            if (prefs.sendShots && (kick || waited >= 60)) {
              kick = false
              waited = 0
              delay(2_000) // a just-taken photo is still being written
              try {
                syncOnce()
              } catch (e: Exception) {
                Log.w(tag, "sync: $e")
              }
            }
            delay(1_000)
            waited++
          }
        }
  }

  fun stop() {
    observer?.let { ctx.contentResolver.unregisterContentObserver(it) }
    observer = null
    loop?.cancel()
    loop = null
  }

  fun nudge() {
    kick = true
  }

  private fun syncOnce() {
    if (!prefs.sendShots) return
    if (!allowed()) {
      onState(prefs.shotsSent, 0, "", "Allow access to photos so new ones can be sent.")
      return
    }
    val since = prefs.shotsSince
    val sent = prefs.shotIds()
    val todo = ArrayList<Triple<Long, String, Long>>() // id, kind, taken ms
    val cols =
        arrayOf(
            MediaStore.Images.Media._ID,
            MediaStore.Images.Media.DATE_ADDED,
            MediaStore.Images.Media.DATE_TAKEN,
            MediaStore.Images.Media.RELATIVE_PATH,
            MediaStore.Images.Media.SIZE,
        )
    ctx.contentResolver
        .query(
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
            cols,
            "${MediaStore.Images.Media.DATE_ADDED} >= ? AND ${MediaStore.Images.Media.IS_PENDING} = 0",
            arrayOf(since.toString()),
            "${MediaStore.Images.Media.DATE_ADDED} ASC",
        )
        ?.use { c ->
          while (c.moveToNext()) {
            val id = c.getLong(0)
            val added = c.getLong(1)
            val path = c.getString(3)
            if (!Shots.wanted(added, since, id, sent, path)) continue
            if (c.getLong(4) > maxBytes) {
              prefs.addShotId(id) // too big to send; don't keep trying
              continue
            }
            val taken = c.getLong(2).takeIf { it > 0 } ?: (added * 1000)
            todo += Triple(id, Shots.kind(path)!!, taken)
          }
        }
    var last = ""
    var note = ""
    for ((i, t) in todo.withIndex()) {
      if (!prefs.sendShots) break
      val uri = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, t.first)
      val bytes =
          try {
            ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() }
          } catch (e: Exception) {
            null
          }
      if (bytes == null) {
        prefs.addShotId(t.first) // deleted before it could be sent
        continue
      }
      val saved = upload(bytes, t.second, t.third)
      if (saved == null) {
        note = "EVO-X1 didn't take the last picture. I'll try again in a minute."
        onState(prefs.shotsSent, todo.size - i, last, note)
        return
      }
      prefs.addShotId(t.first)
      prefs.shotsSent = prefs.shotsSent + 1
      last = saved
    }
    onState(prefs.shotsSent, 0, last, note)
  }
}
