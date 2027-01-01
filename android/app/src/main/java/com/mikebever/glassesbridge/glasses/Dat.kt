package com.mikebever.glassesbridge.glasses

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import androidx.core.content.ContextCompat
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.LinkState
import com.meta.wearable.dat.core.types.DeviceCompatibility
import com.meta.wearable.dat.core.types.DeviceIdentifier
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.core.types.RegistrationState
import com.meta.wearable.dat.core.types.WearablesError
import com.mikebever.glassesbridge.core.MetaAiWords
import com.mikebever.glassesbridge.core.Registration
import com.mikebever.glassesbridge.core.Tri
import com.mikebever.glassesbridge.service.Bridge
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * The toolkit itself: initialize once (after the Bluetooth permission), then mirror registration,
 * the paired glasses and their battery into [Bridge] for every screen.
 */
object Dat {
  const val META_AI_PACKAGE = "com.facebook.stella"
  private const val TAG = "GB.Dat"

  @Volatile
  var ready = false
    private set

  private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
  private var monitoring = false
  private val deviceJobs = HashMap<DeviceIdentifier, Job>()

  fun bluetoothGranted(ctx: Context): Boolean =
      Build.VERSION.SDK_INT < Build.VERSION_CODES.S ||
          ContextCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT) ==
              PackageManager.PERMISSION_GRANTED

  /** Safe to call often; does nothing until Bluetooth is allowed. */
  @Synchronized
  fun init(ctx: Context): Boolean {
    if (ready) return true
    if (!bluetoothGranted(ctx)) return false
    Wearables.initialize(ctx.applicationContext)
        .fold(
            onSuccess = { ready = true },
            onFailure = { error, _ ->
              if (error == WearablesError.ALREADY_INITIALIZED) ready = true
              else Log.w(TAG, "initialize failed: ${error.description}")
            },
        )
    if (ready) startMonitoring()
    return ready
  }

  fun installed(ctx: Context, pkg: String): Boolean =
      try {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
          ctx.packageManager.getPackageInfo(pkg, PackageManager.PackageInfoFlags.of(0))
        } else {
          @Suppress("DEPRECATION") ctx.packageManager.getPackageInfo(pkg, 0)
        }
        true
      } catch (_: PackageManager.NameNotFoundException) {
        false
      }

  fun metaAiInstalled(ctx: Context) = installed(ctx, META_AI_PACKAGE)

  private fun startMonitoring() {
    if (monitoring) return
    monitoring = true
    scope.launch {
      Wearables.registrationState.collect { st ->
        Bridge.glasses { it.copy(registration = st.toRegistration(), devMode = safeDevMode()) }
      }
    }
    scope.launch {
      Wearables.registrationErrorStream.collect { err ->
        // Raw SDK text goes to the debug log only; the screen gets plain words.
        Log.w(TAG, "registration error: $err: ${err.description}")
        Bridge.error(MetaAiWords.registration(err.toString(), err.description))
      }
    }
    scope.launch {
      Wearables.devices.collect { ids ->
        synchronized(deviceJobs) {
          (deviceJobs.keys - ids).forEach { deviceJobs.remove(it)?.cancel() }
          for (id in ids) {
            if (deviceJobs.containsKey(id)) continue
            val flow = Wearables.devicesMetadata[id] ?: continue
            deviceJobs[id] =
                scope.launch {
                  flow.collect { d ->
                    Bridge.glasses {
                      it.copy(
                          connected = d.linkState == LinkState.CONNECTED,
                          name = d.name,
                          battery = d.batteryLevel.takeIf { b -> b in 0..100 },
                          updateNeeded = d.compatibility == DeviceCompatibility.DEVICE_UPDATE_REQUIRED,
                      )
                    }
                  }
                }
          }
        }
        Bridge.glasses { it.copy(devices = ids.size) }
        if (ids.isEmpty()) Bridge.glasses { it.copy(connected = false, battery = null) }
      }
    }
  }

  private fun safeDevMode(): Boolean = try { Wearables.isDevMode } catch (_: Exception) { false }

  /** Asks the toolkit (no prompt, no app switch) whether a glasses permission is granted. */
  suspend fun permission(p: Permission): Tri {
    if (!ready) return Tri.UNKNOWN
    return Wearables.checkPermissionStatus(p)
        .fold(
            onSuccess = { if (it == PermissionStatus.Granted) Tri.YES else Tri.NO },
            onFailure = { _, _ -> Tri.UNKNOWN },
        )
  }

  /** Refreshes both glasses permissions into [Bridge]. */
  suspend fun refreshPermissions() {
    if (!ready) return
    val cam = permission(Permission.CAMERA)
    val mic = permission(Permission.MICROPHONE)
    Bridge.glasses { it.copy(camera = cam, mic = mic, devMode = safeDevMode()) }
  }

  private fun RegistrationState.toRegistration(): Registration =
      when (this) {
        RegistrationState.UNAVAILABLE -> Registration.UNAVAILABLE
        RegistrationState.AVAILABLE -> Registration.AVAILABLE
        RegistrationState.REGISTERING -> Registration.REGISTERING
        RegistrationState.REGISTERED -> Registration.REGISTERED
        RegistrationState.UNREGISTERING -> Registration.UNREGISTERING
      }
}
