package com.mikebever.glassesbridge.core

/** What the Setup screen checks, in the order the user fixes them. */
enum class Check {
  BLUETOOTH,
  META_AI_APP,
  REGISTERED,
  GLASSES,
  GLASSES_CAMERA,
  GLASSES_MIC,
  PHONE_MIC,
  NOTIFICATIONS,
  SERVER,
}

/** One button per fix. */
enum class Fix {
  NONE,
  ALLOW_BLUETOOTH,
  INSTALL_META_AI,
  REGISTER,
  OPEN_META_AI,
  ALLOW_GLASSES_CAMERA,
  ALLOW_GLASSES_MIC,
  ALLOW_MICROPHONE,
  ALLOW_NOTIFICATIONS,
  OPEN_TAILSCALE,
  RETRY_SERVER,
  ALLOW_PHOTOS,
}

enum class Tri {
  YES,
  NO,
  UNKNOWN,
}

/** Mirrors DAT's RegistrationState, plus NOT_STARTED before the toolkit is initialized. */
enum class Registration {
  NOT_STARTED,
  UNAVAILABLE,
  AVAILABLE,
  REGISTERING,
  REGISTERED,
  UNREGISTERING,
}

enum class ServerReach {
  UNKNOWN,
  CHECKING,
  OK,
  NOT_ALLOWED,
  WRONG_SERVICE,
  UNREACHABLE,
}

data class SetupInputs(
    val bluetoothGranted: Boolean,
    val metaAiInstalled: Boolean,
    val registration: Registration,
    val devMode: Boolean,
    val glassesConnected: Boolean,
    val glassesCamera: Tri,
    val glassesMic: Tri,
    val phoneMicGranted: Boolean,
    val notificationsGranted: Boolean,
    val server: ServerReach,
    val serverDetail: String = "",
    val tailscaleInstalled: Boolean = true,
)

data class SetupItem(
    val check: Check,
    val title: String,
    val ok: Boolean,
    val detail: String,
    val fix: Fix = Fix.NONE,
    val fixLabel: String = "",
    /** Without it nothing works; optional items only limit some features. */
    val required: Boolean = true,
)

object SetupChecklist {
  fun evaluate(i: SetupInputs): List<SetupItem> {
    val items = ArrayList<SetupItem>()
    items +=
        if (i.bluetoothGranted) SetupItem(Check.BLUETOOTH, "Bluetooth permission", true, "Allowed.")
        else
            SetupItem(
                Check.BLUETOOTH,
                "Bluetooth permission",
                false,
                "Needed to talk to the glasses.",
                Fix.ALLOW_BLUETOOTH,
                "Allow",
            )

    items +=
        if (i.metaAiInstalled) SetupItem(Check.META_AI_APP, "Meta AI app", true, "Installed.")
        else
            SetupItem(
                Check.META_AI_APP,
                "Meta AI app",
                false,
                "Install Meta AI and sign in. It pairs the glasses with this phone.",
                Fix.INSTALL_META_AI,
                "Get Meta AI",
            )

    val registered = i.registration == Registration.REGISTERED
    items +=
        when {
          registered ->
              SetupItem(
                  Check.REGISTERED,
                  "Connected to Meta AI",
                  true,
                  if (i.devMode) "Registered in Developer Mode." else "Registered.",
              )
          !i.bluetoothGranted || !i.metaAiInstalled ->
              SetupItem(Check.REGISTERED, "Connected to Meta AI", false, "Do the steps above first.")
          i.registration == Registration.REGISTERING ->
              SetupItem(
                  Check.REGISTERED,
                  "Connected to Meta AI",
                  false,
                  "Waiting for Meta AI. Approve Glasses Bridge there.",
                  Fix.OPEN_META_AI,
                  "Open Meta AI",
              )
          else ->
              SetupItem(
                  Check.REGISTERED,
                  "Connected to Meta AI",
                  false,
                  "Turn on Developer Mode in Meta AI first, then connect.",
                  Fix.REGISTER,
                  "Connect",
              )
        }

    items +=
        when {
          i.glassesConnected -> SetupItem(Check.GLASSES, "Glasses", true, "Connected.")
          !registered -> SetupItem(Check.GLASSES, "Glasses", false, "Connect to Meta AI first.")
          else ->
              SetupItem(
                  Check.GLASSES,
                  "Glasses",
                  false,
                  "Not connected. Unfold them, put them on and check Bluetooth.",
                  Fix.OPEN_META_AI,
                  "Open Meta AI",
              )
        }

    items += glassesPermission(Check.GLASSES_CAMERA, "Glasses camera", i.glassesCamera, registered,
        Fix.ALLOW_GLASSES_CAMERA, "Needed for Live, Read screen and photos.")
    items += glassesPermission(Check.GLASSES_MIC, "Glasses microphone", i.glassesMic, registered,
        Fix.ALLOW_GLASSES_MIC, "Needed for voice commands on the glasses.", required = false)

    items +=
        if (i.phoneMicGranted) SetupItem(Check.PHONE_MIC, "Microphone permission", true, "Allowed.")
        else
            SetupItem(
                Check.PHONE_MIC,
                "Microphone permission",
                false,
                "Needed for Live: your voice comes in through the glasses headset link.",
                Fix.ALLOW_MICROPHONE,
                "Allow",
            )

    items +=
        if (i.notificationsGranted) SetupItem(Check.NOTIFICATIONS, "Notifications", true, "Allowed.", required = false)
        else
            SetupItem(
                Check.NOTIFICATIONS,
                "Notifications",
                false,
                "Shows the Stop control and tells you when a job needs you.",
                Fix.ALLOW_NOTIFICATIONS,
                "Allow",
                required = false,
            )

    items +=
        when (i.server) {
          ServerReach.OK -> SetupItem(Check.SERVER, "Server", true, "EVO-X1 answered.")
          ServerReach.CHECKING, ServerReach.UNKNOWN ->
              SetupItem(Check.SERVER, "Server", false, "Checking...", Fix.RETRY_SERVER, "Check again")
          ServerReach.NOT_ALLOWED ->
              SetupItem(
                  Check.SERVER,
                  "Server",
                  false,
                  "The server is up but this phone's Tailscale login isn't on its allowed list.",
                  Fix.RETRY_SERVER,
                  "Check again",
              )
          ServerReach.WRONG_SERVICE ->
              SetupItem(
                  Check.SERVER,
                  "Server",
                  false,
                  "Something answered, but not Glasses Bridge. Check the address below." +
                      detailSuffix(i.serverDetail),
                  Fix.RETRY_SERVER,
                  "Check again",
              )
          ServerReach.UNREACHABLE ->
              if (!i.tailscaleInstalled)
                  SetupItem(Check.SERVER, "Server", false, "Install Tailscale and sign in." + detailSuffix(i.serverDetail),
                      Fix.OPEN_TAILSCALE, "Get Tailscale")
              else
                  SetupItem(
                      Check.SERVER,
                      "Server",
                      false,
                      "Can't reach EVO-X1. Turn Tailscale on." + detailSuffix(i.serverDetail),
                      Fix.OPEN_TAILSCALE,
                      "Open Tailscale",
                  )
        }
    return items
  }

  fun missing(items: List<SetupItem>): List<SetupItem> = items.filter { !it.ok }

  fun blocking(items: List<SetupItem>): List<SetupItem> = items.filter { !it.ok && it.required }

  private fun detailSuffix(d: String) = if (d.isBlank()) "" else " ($d)"

  private fun glassesPermission(
      check: Check,
      title: String,
      status: Tri,
      registered: Boolean,
      fix: Fix,
      why: String,
      required: Boolean = true,
  ): SetupItem =
      when {
        status == Tri.YES -> SetupItem(check, title, true, "Allowed.", required = required)
        !registered -> SetupItem(check, title, false, "Connect to Meta AI first.", required = required)
        else -> SetupItem(check, title, false, "$why Meta AI asks once.", fix, "Allow", required = required)
      }
}
