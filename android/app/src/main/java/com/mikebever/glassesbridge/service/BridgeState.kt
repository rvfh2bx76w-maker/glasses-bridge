package com.mikebever.glassesbridge.service

import com.mikebever.glassesbridge.core.Registration
import com.mikebever.glassesbridge.core.ServerReach
import com.mikebever.glassesbridge.core.Tri
import com.mikebever.glassesbridge.core.TranscriptLine
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

enum class LinkStatus {
  OFF,
  CONNECTING,
  UP,
  DOWN,
}

data class GlassesUi(
    val registration: Registration = Registration.NOT_STARTED,
    val devMode: Boolean = false,
    val connected: Boolean = false,
    /** Glasses paired with Meta AI that the toolkit knows about. */
    val devices: Int = 0,
    val name: String = "",
    val battery: Int? = null,
    val session: String = "off",
    val video: String = "off",
    val speech: Boolean = false,
    val inputs: Boolean = false,
    val camera: Tri = Tri.UNKNOWN,
    val mic: Tri = Tri.UNKNOWN,
    val updateNeeded: Boolean = false,
)

enum class LivePhase {
  OFF,
  CONNECTING,
  READY,
  RECONNECTING,
}

data class LiveUi(
    val phase: LivePhase = LivePhase.OFF,
    val transcript: List<TranscriptLine> = emptyList(),
    val route: String = "",
    val note: String = "",
    val speaking: Boolean = false,
)

enum class ReadPhase {
  IDLE,
  STARTING_VIDEO,
  READING,
  DONE,
  FAILED,
}

data class ReadUi(val phase: ReadPhase = ReadPhase.IDLE, val text: String = "", val error: String = "")

/** What the conductor (server/flow.py) last told us, from its `state` and `say` messages. */
data class ModuleUi(
    val phase: String = "idle",
    val module: String = "",
    val title: String = "",
    val photos: Int = 0,
    val minPhotos: Int = 0,
    val maxPhotos: Int = 0,
    val transcript: String = "",
    val question: String = "",
    val options: List<String> = emptyList(),
    val status: String = "",
    val hint: String = "",
    val said: List<String> = emptyList(),
    val starting: String = "",
)

/** Ask any AI: who answers, the wake word, and the last question and answer. */
data class AssistUi(
    val current: String = "",
    val choices: List<com.mikebever.glassesbridge.core.AiChoice> = emptyList(),
    /** "listening", "off", "waiting", or a reason it can't listen. */
    val wake: String = "off",
    val phrase: String = "",
    val busy: String = "",
    val heard: String = "",
    val answer: String = "",
    val who: String = "",
)

data class ShotsUi(
    val on: Boolean = false,
    val allowed: Boolean = true,
    val sent: Int = 0,
    val waiting: Int = 0,
    val last: String = "",
    val note: String = "",
    val folder: String = "",
)

data class ServerUi(
    val reach: ServerReach = ServerReach.UNKNOWN,
    val detail: String = "",
    val version: String = "",
)

data class AiHubUi(
    val loading: Boolean = false,
    val heliosOnline: Boolean = false,
    val projects: List<com.mikebever.glassesbridge.core.AiProject> = emptyList(),
    val chats: List<com.mikebever.glassesbridge.core.AiChatSummary> = emptyList(),
    val openChat: com.mikebever.glassesbridge.core.AiChatDetail? = null,
    val openLoading: Boolean = false,
    val replyBusy: String = "",
    val activeVoiceChatKey: String = "",
    val error: String = "",
)

data class UiState(
    val running: Boolean = false,
    val control: LinkStatus = LinkStatus.OFF,
    val media: LinkStatus = LinkStatus.OFF,
    val linkDetail: String = "",
    val server: ServerUi = ServerUi(),
    val glasses: GlassesUi = GlassesUi(),
    val live: LiveUi = LiveUi(),
    val read: ReadUi = ReadUi(),
    val module: ModuleUi = ModuleUi(),
    val assist: AssistUi = AssistUi(),
    val shots: ShotsUi = ShotsUi(),
    val aiHub: AiHubUi = AiHubUi(),
    val modules: Map<String, String> = emptyMap(),
    val listen: String = "off",
    val error: String = "",
    val errorId: Long = 0,
)

/** Process-wide state: the service writes it, the screens read it. */
object Bridge {
  private val _state = MutableStateFlow(UiState())
  val state: StateFlow<UiState> = _state.asStateFlow()

  @Volatile var uiVisible: Boolean = false

  fun update(f: (UiState) -> UiState) = _state.update(f)

  fun glasses(f: (GlassesUi) -> GlassesUi) = _state.update { it.copy(glasses = f(it.glasses)) }

  private val gate = com.mikebever.glassesbridge.core.ErrorGate()

  /** Shows [message] on the main screen, unless the user dismissed the same words recently. */
  fun error(message: String) {
    if (!gate.allow(message, System.currentTimeMillis())) return
    _state.update { it.copy(error = message, errorId = it.errorId + 1) }
  }

  /** Dismiss: hides the card and keeps the same message from popping straight back. */
  fun clearError() {
    val current = _state.value.error
    gate.dismiss(current, System.currentTimeMillis())
    _state.update { if (it.error == current) it.copy(error = "") else it }
  }
}
