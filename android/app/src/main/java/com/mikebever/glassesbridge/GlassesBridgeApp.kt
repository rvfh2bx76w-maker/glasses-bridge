package com.mikebever.glassesbridge

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import com.mikebever.glassesbridge.glasses.Dat

class GlassesBridgeApp : Application() {
  override fun onCreate() {
    super.onCreate()
    val nm = getSystemService(NotificationManager::class.java)
    nm.createNotificationChannel(
        NotificationChannel(CHANNEL_SERVICE, "Running", NotificationManager.IMPORTANCE_LOW).apply {
          description = "Shows while Glasses Bridge is connected, with a Stop button."
          setShowBadge(false)
        })
    nm.createNotificationChannel(
        NotificationChannel(CHANNEL_ALERTS, "Needs you", NotificationManager.IMPORTANCE_HIGH).apply {
          description = "A job is ready or waiting for your answer."
        })
    Dat.init(this)
  }

  companion object {
    const val CHANNEL_SERVICE = "service"
    const val CHANNEL_ALERTS = "alerts"
  }
}
