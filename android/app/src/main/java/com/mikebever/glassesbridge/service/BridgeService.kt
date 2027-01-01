package com.mikebever.glassesbridge.service

import android.Manifest
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.mikebever.glassesbridge.GlassesBridgeApp
import com.mikebever.glassesbridge.MainActivity
import com.mikebever.glassesbridge.R
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * The one foreground service. It owns the glasses session, the server links and audio, so
 * everything keeps working with the screen off and after the app's screen is closed.
 */
class BridgeService : Service() {
  private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
  private var engine: BridgeEngine? = null
  private var lastTypes = -1

  override fun onBind(intent: Intent?): IBinder? = null

  override fun onCreate() {
    super.onCreate()
    goForeground("Starting...")
    val e = BridgeEngine(this, scope)
    e.onLiveChanged = { refreshNotification(e.summary(Bridge.state.value)) }
    e.ensureMicType = { ensureMicType() }
    Prefs(this).runAtBoot = true
    engine = e
    e.start()
    scope.launch {
      Bridge.state.map { e.summary(it) }.distinctUntilChanged().collect { refreshNotification(it) }
    }
  }

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    // Every startForegroundService() must be answered with startForeground(); the app is visible
    // then, so this is also when the microphone type can be added.
    if (intent?.getBooleanExtra(EXTRA_FOREGROUND, false) == true) {
      goForeground(engine?.summary(Bridge.state.value) ?: "Starting...")
    }
    when (val action = intent?.action) {
      ACTION_STOP -> {
        Prefs(this).runAtBoot = false // Mike stopped it: don't bring it back after a restart
        stopSelfCleanly()
        return START_NOT_STICKY
      }
      null, ACTION_START -> Unit
      else -> engine?.onAction(action, intent.getStringExtra(EXTRA_ARG))
    }
    return START_STICKY
  }

  private fun stopSelfCleanly() {
    engine?.shutdown()
    engine = null
    ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
    stopSelf()
  }

  override fun onDestroy() {
    engine?.shutdown()
    engine = null
    scope.cancel()
    super.onDestroy()
  }

  /** True when the service can record now, upgrading the foreground type if Android allows it. */
  private fun ensureMicType(): Boolean {
    if (!micGranted()) return false
    if (lastTypes != -1 && (lastTypes and ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) != 0) return true
    goForeground(engine?.summary(Bridge.state.value) ?: "Live")
    return lastTypes != -1 && (lastTypes and ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) != 0
  }

  private fun micGranted() =
      ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

  /** connectedDevice always; microphone too once the mic permission is granted (Live in the background). */
  private fun goForeground(text: String) {
    val types =
        ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE or
            (if (micGranted()) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0)
    val n = notification(text)
    try {
      ServiceCompat.startForeground(this, NOTIFY_ID, n, types)
      lastTypes = types
    } catch (e: Exception) {
      // Android refuses the microphone type when it can't be used from the background right now.
      Log.w("GB.Service", "startForeground($types): $e")
      if (types != ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE) {
        try {
          ServiceCompat.startForeground(this, NOTIFY_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
          lastTypes = ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
        } catch (e2: Exception) {
          Log.e("GB.Service", "startForeground failed: $e2")
          stopSelf()
        }
      }
    }
  }

  private var lastText = ""

  /** Updates the text in place; startForeground() again only happens from the visible app. */
  private fun refreshNotification(text: String) {
    lastText = text
    try {
      getSystemService(NotificationManager::class.java).notify(NOTIFY_ID, notification(text))
    } catch (e: SecurityException) {
      Log.w("GB.Service", "notify: $e")
    }
  }

  private fun notification(text: String): Notification {
    val open =
        PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    val stop =
        PendingIntent.getService(
            this, 1, Intent(this, BridgeService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)
    val b =
        NotificationCompat.Builder(this, GlassesBridgeApp.CHANNEL_SERVICE)
            .setSmallIcon(R.drawable.ic_stat_glasses)
            .setContentTitle("Glasses Bridge")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(open)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .addAction(0, "Stop", stop)
    if (Bridge.state.value.live.phase != LivePhase.OFF) {
      val endLive =
          PendingIntent.getService(
              this, 2, Intent(this, BridgeService::class.java).setAction(BridgeEngine.ACTION_LIVE_STOP),
              PendingIntent.FLAG_IMMUTABLE)
      b.addAction(0, "End Live", endLive)
    }
    return b.build()
  }

  companion object {
    const val ACTION_START = "start"
    const val ACTION_STOP = "stop"
    const val EXTRA_ARG = "arg"
    private const val EXTRA_FOREGROUND = "fg"
    private const val NOTIFY_ID = 1

    /** Starts the service if needed and hands it one action. Call from the visible app. */
    fun send(context: Context, action: String = ACTION_START, arg: String? = null) {
      val i = Intent(context, BridgeService::class.java).setAction(action).putExtra(EXTRA_FOREGROUND, true)
      if (arg != null) i.putExtra(EXTRA_ARG, arg)
      try {
        ContextCompat.startForegroundService(context, i)
      } catch (e: Exception) {
        Log.w("GB.Service", "start failed: $e")
        Bridge.error("Couldn't start the background service: ${e.message}")
      }
    }

    fun stop(context: Context) {
      context.startService(Intent(context, BridgeService::class.java).setAction(ACTION_STOP))
    }
  }
}
