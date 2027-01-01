package com.mikebever.glassesbridge.service

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.util.Log
import androidx.core.content.ContextCompat

/**
 * After the phone restarts (or the app is updated), starts the bridge again if it was running
 * when the phone went down. Live still needs the app opened once (Android blocks the mic for
 * services started at boot); glasses buttons, voice commands and job readbacks work right away.
 */
class BootReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent) {
    val a = intent.action
    if (a != Intent.ACTION_BOOT_COMPLETED && a != Intent.ACTION_LOCKED_BOOT_COMPLETED && a != Intent.ACTION_MY_PACKAGE_REPLACED) return
    if (!Prefs(context).runAtBoot) return
    if (ContextCompat.checkSelfPermission(context, Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) return
    try {
      ContextCompat.startForegroundService(context, Intent(context, BridgeService::class.java).setAction(BridgeService.ACTION_START))
    } catch (e: Exception) {
      Log.w("GB.Boot", "start after boot failed: $e")
    }
  }
}
