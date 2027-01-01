package com.mikebever.glassesbridge.core

/**
 * Everything the main screen shows about readiness, computed from the same [SetupItem] list the
 * Setup screen shows, so the two screens can never disagree.
 */
enum class Level {
  GOOD,
  WARN,
  BAD,
}

data class StatusPill(val label: String, val value: String, val level: Level)

/** Counts and wording shared by the main screen card and the Setup screen header. */
data class SetupSummary(val missing: Int, val blocking: Int, val first: SetupItem?) {
  val ready: Boolean
    get() = missing == 0

  /** "Everything is ready." / "1 to fix" / "5 to fix (3 needed to start)". */
  val headline: String
    get() =
        when {
          missing == 0 -> "Everything is ready."
          blocking == 0 -> "$missing to fix (optional)"
          blocking == missing -> "$missing to fix"
          else -> "$missing to fix ($blocking needed)"
        }
}

/** The server link as the main screen sees it. */
enum class ServerLink {
  OFF,
  CONNECTING,
  UP,
  DOWN,
}

/** What a home tile needs before it can start. */
data class HomeInputs(
    val running: Boolean,
    val control: ServerLink,
    val media: ServerLink,
    val glassesConnected: Boolean,
    val glassesBattery: Int? = null,
    val phoneMicGranted: Boolean,
    val tailscaleInstalled: Boolean = true,
)

enum class Tile {
  LIVE,
  READ,
  LIST_IT,
  MAKE_A_PART,
}

/** ready = the tile can start now; otherwise [reason] says why, in plain words, on the tile. */
data class TileGate(val ready: Boolean, val reason: String = "")

object HomeModel {
  fun summary(items: List<SetupItem>): SetupSummary {
    val missing = items.filter { !it.ok }
    return SetupSummary(
        missing = missing.size,
        blocking = missing.count { it.required },
        first = missing.firstOrNull { it.required } ?: missing.firstOrNull(),
    )
  }

  fun pills(items: List<SetupItem>, h: HomeInputs, registration: Registration): List<StatusPill> {
    val glasses =
        when {
          h.glassesConnected && h.glassesBattery != null -> StatusPill("Glasses", "Connected · ${h.glassesBattery}%", Level.GOOD)
          h.glassesConnected -> StatusPill("Glasses", "Connected", Level.GOOD)
          else -> StatusPill("Glasses", "Not connected", Level.BAD)
        }
    val server =
        when {
          !h.running -> StatusPill("Server", "Stopped", Level.BAD)
          h.control == ServerLink.UP -> StatusPill("Server", "Connected", Level.GOOD)
          h.control == ServerLink.CONNECTING -> StatusPill("Server", "Connecting", Level.WARN)
          else -> StatusPill("Server", "Offline", Level.BAD)
        }
    return listOf(glasses, server, metaAiPill(items, registration))
  }

  /** Meta AI pill from the checklist rows, so it says what Setup says. */
  fun metaAiPill(items: List<SetupItem>, registration: Registration): StatusPill {
    val app = items.firstOrNull { it.check == Check.META_AI_APP }
    val reg = items.firstOrNull { it.check == Check.REGISTERED }
    val bt = items.firstOrNull { it.check == Check.BLUETOOTH }
    return when {
      app != null && !app.ok -> StatusPill("Meta AI", "Not installed", Level.BAD)
      reg != null && reg.ok -> StatusPill("Meta AI", "Ready", Level.GOOD)
      bt != null && !bt.ok -> StatusPill("Meta AI", "Needs Bluetooth", Level.BAD)
      registration == Registration.REGISTERING -> StatusPill("Meta AI", "Connecting", Level.WARN)
      else -> StatusPill("Meta AI", "Not connected", Level.WARN)
    }
  }

  fun gate(tile: Tile, h: HomeInputs): TileGate {
    if (!h.running) return TileGate(false, "Glasses Bridge is stopped. Tap Start.")
    val server = if (tile == Tile.READ) h.media else h.control
    val serverReason =
        when {
          server == ServerLink.UP -> null
          server == ServerLink.CONNECTING -> "Connecting to EVO-X1..."
          !h.tailscaleInstalled -> "Can't reach EVO-X1. Install Tailscale."
          else -> "Can't reach EVO-X1. Turn on Tailscale."
        }
    return when (tile) {
      Tile.LIVE ->
          when {
            !h.phoneMicGranted -> TileGate(false, "Needs the microphone. Allow it in Setup.")
            serverReason != null -> TileGate(false, serverReason)
            else -> TileGate(true)
          }
      Tile.READ, Tile.LIST_IT, Tile.MAKE_A_PART ->
          when {
            serverReason != null -> TileGate(false, serverReason)
            !h.glassesConnected -> TileGate(false, "Glasses aren't connected. Unfold them, then check Setup.")
            else -> TileGate(true)
          }
    }
  }
}

/**
 * Turns the toolkit's registration and permission errors into words a person can act on. The raw
 * text belongs in the debug log only.
 */
object MetaAiWords {
  const val NOT_READY =
      "Meta AI isn't ready yet: sign in to Meta AI, turn on Developer Mode, then tap Connect in Setup."

  /** [code] is the error's enum name (or toString), [description] the SDK's own text. */
  fun registration(code: String, description: String = ""): String {
    val t = (code + " " + description).lowercase()
    return when {
      "not_installed" in t || "not installed" in t || "app_not_found" in t ->
          "Meta AI isn't installed. Install it from Setup, sign in, then tap Connect."
      "network" in t || "internet" in t || "offline" in t ->
          "Meta AI couldn't reach the internet. Check the phone's connection, then tap Connect in Setup."
      "cancel" in t || "denied" in t || "declined" in t || "rejected" in t ->
          "Connecting was cancelled in Meta AI. Tap Connect in Setup and approve Glasses Bridge."
      "already" in t && "regist" in t -> "Already connected to Meta AI."
      "update" in t || "version" in t -> "Meta AI needs an update. Update it from the Play Store, then tap Connect in Setup."
      else -> NOT_READY
    }
  }

  fun permission(code: String, description: String = ""): String {
    val t = (code + " " + description).lowercase()
    return when {
      "not_installed" in t || "not installed" in t -> "Meta AI isn't installed. Install it from Setup."
      "not_registered" in t || "not registered" in t || "unregistered" in t ->
          "Connect to Meta AI first (Setup), then allow the glasses permission."
      "cancel" in t || "denied" in t || "declined" in t -> "The glasses permission wasn't allowed. Tap Allow in Setup to try again."
      "device" in t || "glasses" in t || "disconnected" in t ->
          "The glasses aren't connected. Unfold them, then tap Allow in Setup again."
      else -> "Meta AI couldn't ask for the glasses permission. Sign in to Meta AI, then tap Allow in Setup."
    }
  }
}

/** Keeps a dismissed message from coming straight back when the SDK repeats it. */
class ErrorGate(private val quietMs: Long = 10 * 60_000L) {
  private val dismissed = HashMap<String, Long>()

  @Synchronized
  fun dismiss(message: String, now: Long) {
    if (message.isNotBlank()) dismissed[message] = now
  }

  @Synchronized
  fun allow(message: String, now: Long): Boolean {
    val at = dismissed[message] ?: return true
    if (now - at >= quietMs) {
      dismissed.remove(message)
      return true
    }
    return false
  }
}
