package com.mikebever.glassesbridge.ui

import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.TextSnippet
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Sell
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Switch
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mikebever.glassesbridge.MainActivity
import com.mikebever.glassesbridge.core.HomeInputs
import com.mikebever.glassesbridge.core.HomeModel
import com.mikebever.glassesbridge.core.Level
import com.mikebever.glassesbridge.core.SetupItem
import com.mikebever.glassesbridge.core.StatusPill
import com.mikebever.glassesbridge.core.Tile
import com.mikebever.glassesbridge.core.TileGate
import com.mikebever.glassesbridge.service.Bridge
import com.mikebever.glassesbridge.service.LivePhase
import com.mikebever.glassesbridge.service.ReadPhase
import com.mikebever.glassesbridge.service.UiState
import kotlinx.coroutines.delay

private const val LIST_IT = "list-it"
private const val MAKE_A_PART = "make-a-part"

/** How long a tapped tile says "Starting..." before the engine's own state takes over. */
private const val PRESSED_MS = 4_000L

/** How long a blocked tile stays highlighted after a tap. */
private const val FLASH_MS = 2_500L

/** What one tile shows right now. */
private data class TileView(
    val title: String,
    val subtitle: String,
    val busy: Boolean,
    /** Prerequisites are met (or it's already running, so a tap controls it). */
    val enabled: Boolean,
    val problem: Boolean = false,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MainScreen(s: UiState, items: List<SetupItem>, home: HomeInputs, actions: UiActions, onOpenSetup: () -> Unit) {
  val context = LocalContext.current
  var pressed by remember { mutableStateOf<Tile?>(null) }
  var flash by remember { mutableStateOf<Tile?>(null) }
  var tapStamp by remember { mutableStateOf(0L) }
  LaunchedEffect(pressed, tapStamp) {
    if (pressed != null) {
      delay(PRESSED_MS)
      pressed = null
    }
  }
  LaunchedEffect(flash, tapStamp) {
    if (flash != null) {
      delay(FLASH_MS)
      flash = null
    }
  }

  val views = tileViews(s, home, pressed)
  val onTap: (Tile) -> Unit = { tile ->
    val v = views.getValue(tile)
    tapStamp = System.nanoTime()
    if (!v.enabled) {
      // Blocked: say why on the tile (it already shows the reason) and in a toast.
      flash = tile
      Toast.makeText(context, v.subtitle, Toast.LENGTH_SHORT).show()
    } else {
      if (!v.busy) pressed = tile
      actions.tile(tileAction(tile))
    }
  }

  Scaffold(
      containerColor = MaterialTheme.colorScheme.background,
      topBar = {
        TopAppBar(
            title = { Text("Glasses Bridge", fontWeight = FontWeight.SemiBold) },
            actions = {
              IconButton(onClick = onOpenSetup) { Icon(Icons.Filled.Settings, contentDescription = "Setup") }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
        )
      },
  ) { pad ->
    BoxWithConstraints(Modifier.fillMaxSize().padding(pad)) {
      val wide = maxWidth >= 600.dp && maxWidth > maxHeight
      val status: @Composable ColumnScope.() -> Unit = {
        StatusStrip(HomeModel.pills(items, home, s.glasses.registration), onOpenSetup)
        StatusBanners(s, items, actions, onOpenSetup)
      }
      val live: @Composable ColumnScope.() -> Unit = {
        LiveTile(s, views.getValue(Tile.LIVE), flash == Tile.LIVE) { onTap(Tile.LIVE) }
        AskPanel(s, actions)
        ShotsPanel(s, actions)
      }
      val tiles: @Composable ColumnScope.() -> Unit = {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
          HomeTile(Modifier.weight(1f), views.getValue(Tile.READ), Icons.AutoMirrored.Filled.TextSnippet, flash == Tile.READ) {
            onTap(Tile.READ)
          }
          HomeTile(Modifier.weight(1f), views.getValue(Tile.LIST_IT), Icons.Filled.Sell, flash == Tile.LIST_IT) {
            onTap(Tile.LIST_IT)
          }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
          HomeTile(Modifier.weight(1f), views.getValue(Tile.MAKE_A_PART), Icons.Filled.Build, flash == Tile.MAKE_A_PART) {
            onTap(Tile.MAKE_A_PART)
          }
          Spacer(Modifier.weight(1f))
        }
      }
      if (wide) {
        // Landscape: status and Live on the left, the other tiles and the panel on the right.
        Row(Modifier.fillMaxSize().padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
          Column(
              Modifier.weight(1f).fillMaxHeight().verticalScroll(rememberScrollState()),
              verticalArrangement = Arrangement.spacedBy(12.dp),
          ) {
            status()
            live()
            Spacer(Modifier.height(16.dp))
          }
          Column(
              Modifier.weight(1f).fillMaxHeight().verticalScroll(rememberScrollState()),
              verticalArrangement = Arrangement.spacedBy(12.dp),
          ) {
            tiles()
            ActivityPanel(s, actions)
            Spacer(Modifier.height(16.dp))
          }
        }
      } else {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
          status()
          live()
          tiles()
          ActivityPanel(s, actions)
          Spacer(Modifier.height(24.dp))
        }
      }
    }
  }
}

private fun tileAction(t: Tile): String =
    when (t) {
      Tile.LIVE -> MainActivity.TILE_LIVE
      Tile.READ -> MainActivity.TILE_READ
      Tile.LIST_IT -> LIST_IT
      Tile.MAKE_A_PART -> MAKE_A_PART
    }

private fun tileViews(s: UiState, home: HomeInputs, pressed: Tile?): Map<Tile, TileView> {
  val map = HashMap<Tile, TileView>()

  val liveGate = HomeModel.gate(Tile.LIVE, home)
  map[Tile.LIVE] =
      when {
        s.live.phase != LivePhase.OFF -> TileView("Live is on", liveSubtitle(s), busy = false, enabled = true)
        !liveGate.ready -> TileView("Live", liveGate.reason, busy = false, enabled = false, problem = true)
        pressed == Tile.LIVE -> TileView("Live", "Starting...", busy = true, enabled = true)
        else -> TileView("Live", "Talk with Gemini about what you see. Or say \"go live\".", busy = false, enabled = true)
      }

  val readGate = HomeModel.gate(Tile.READ, home)
  val readBusy = s.read.phase == ReadPhase.STARTING_VIDEO || s.read.phase == ReadPhase.READING
  map[Tile.READ] =
      when {
        readBusy -> TileView("Read screen", readSubtitle(s), busy = true, enabled = true)
        !readGate.ready -> TileView("Read screen", readGate.reason, busy = false, enabled = false, problem = true)
        pressed == Tile.READ -> TileView("Read screen", "Starting...", busy = true, enabled = true)
        else -> TileView("Read screen", readSubtitle(s), busy = false, enabled = true, problem = s.read.phase == ReadPhase.FAILED)
      }

  map[Tile.LIST_IT] = moduleView(s, home, Tile.LIST_IT, LIST_IT, "List it", "Photos + a description, ready to post", pressed)
  map[Tile.MAKE_A_PART] = moduleView(s, home, Tile.MAKE_A_PART, MAKE_A_PART, "Make a part", "Measure, design, print", pressed)
  return map
}

private fun moduleView(
    s: UiState,
    home: HomeInputs,
    tile: Tile,
    id: String,
    fallbackTitle: String,
    idle: String,
    pressed: Tile?,
): TileView {
  val title = s.modules[id] ?: fallbackTitle
  val gate: TileGate = HomeModel.gate(tile, home)
  val inProgress = s.module.module == id && s.module.phase != "idle"
  return when {
    inProgress -> TileView(title, "In progress: " + phaseWords(s.module.phase), busy = false, enabled = true)
    isStarting(s, id) -> TileView(title, "Starting...", busy = true, enabled = true)
    !gate.ready -> TileView(title, gate.reason, busy = false, enabled = false, problem = true)
    pressed == tile -> TileView(title, "Starting...", busy = true, enabled = true)
    else -> TileView(title, idle, busy = false, enabled = true)
  }
}

private fun isStarting(s: UiState, id: String): Boolean =
    s.module.starting.isNotEmpty() && s.module.starting == (s.modules[id] ?: id) && s.module.phase == "idle"

private fun liveSubtitle(s: UiState): String =
    when (s.live.phase) {
      LivePhase.OFF -> ""
      LivePhase.CONNECTING -> "Connecting..."
      LivePhase.READY -> if (s.live.speaking) "Gemini is talking. Tap to end Live." else "Listening. Tap to end Live."
      LivePhase.RECONNECTING -> "Reconnecting..."
    }

private fun readSubtitle(s: UiState): String =
    when (s.read.phase) {
      ReadPhase.IDLE -> "Read the text you're looking at"
      ReadPhase.STARTING_VIDEO -> "Starting the glasses camera..."
      ReadPhase.READING -> "Hold still, reading..."
      ReadPhase.DONE -> "Done. Tap to read again"
      ReadPhase.FAILED ->
          if (s.read.error.isBlank()) "Didn't work. Tap to try again"
          else "Didn't work: ${s.read.error} Tap to try again"
    }

fun phaseWords(phase: String): String =
    when (phase) {
      "choose" -> "pick a module"
      "capture" -> "taking photos"
      "describe" -> "describe it"
      "sending" -> "sending"
      "working" -> "working on it"
      "readback" -> "waiting for your answer"
      "confirm_go" -> "say yes to confirm"
      "converse" -> "talking"
      "failed" -> "it failed"
      else -> phase
    }

@Composable
private fun StatusBanners(s: UiState, items: List<SetupItem>, actions: UiActions, onOpenSetup: () -> Unit) {
  if (!s.running) {
    Banner(
        title = "Glasses Bridge is stopped",
        body = "Nothing is connected right now.",
        color = Sky,
        button = "Start",
        onClick = actions::startService,
    )
  }
  // Same summary as the Setup screen's header, so the counts always match.
  val summary = HomeModel.summary(items)
  val first = summary.first
  if (!summary.ready && first != null) {
    Banner(
        title = summary.headline,
        body = first.title + ": " + first.detail,
        color = if (summary.blocking > 0) Warn else Sky,
        button = "Open Setup",
        onClick = onOpenSetup,
    )
  }
  if (s.error.isNotBlank()) {
    Banner(title = "Problem", body = s.error, color = Bad, button = "Dismiss", onClick = { Bridge.clearError() })
  }
}

@Composable
private fun ActivityPanel(s: UiState, actions: UiActions) {
  when {
    s.live.phase != LivePhase.OFF -> LivePanel(s, actions)
    s.module.phase != "idle" -> ModulePanel(s, actions)
    s.module.starting.isNotEmpty() -> InfoCard("Starting ${s.module.starting}", "Waiting for EVO-X1...")
    s.read.phase != ReadPhase.IDLE -> ReadPanel(s)
    else ->
        InfoCard(
            "Hands-free",
            if (s.glasses.inputs || s.glasses.speech)
                "Double-press the capture button on the glasses to start, or say \"go live\"."
            else "Turn on hands-free in Setup to use the glasses buttons and voice.",
        )
  }
}

private fun Level.color(): Color =
    when (this) {
      Level.GOOD -> Good
      Level.WARN -> Warn
      Level.BAD -> Bad
    }

@Composable
private fun StatusStrip(pills: List<StatusPill>, onClick: () -> Unit) {
  Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
    for (p in pills) Pill(Modifier.weight(1f), p.label, p.value, p.level.color(), onClick)
  }
}

@Composable
private fun Pill(modifier: Modifier, label: String, value: String, dot: Color, onClick: () -> Unit) {
  Column(
      modifier
          .background(MaterialTheme.colorScheme.surface, RoundedCornerShape(14.dp))
          .clickable(onClick = onClick)
          .padding(horizontal = 10.dp, vertical = 8.dp)) {
        Text(label, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Row(verticalAlignment = Alignment.CenterVertically) {
          Box(Modifier.size(8.dp).background(dot, CircleShape))
          Spacer(Modifier.width(6.dp))
          Text(value, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
      }
}

@Composable
private fun LiveTile(s: UiState, v: TileView, flash: Boolean, onClick: () -> Unit) {
  val on = s.live.phase != LivePhase.OFF
  val accent =
      when (s.live.phase) {
        LivePhase.OFF -> Sky
        LivePhase.CONNECTING, LivePhase.RECONNECTING -> Warn
        LivePhase.READY -> LiveRed
      }
  val borderColor =
      when {
        flash -> Warn
        on -> accent
        else -> Color.Transparent
      }
  Row(
      Modifier.fillMaxWidth()
          .background(if (on) accent.copy(alpha = 0.18f) else MaterialTheme.colorScheme.surface, RoundedCornerShape(20.dp))
          .border(if (on || flash) 2.dp else 0.dp, borderColor, RoundedCornerShape(20.dp))
          .clickable(role = Role.Button, onClick = onClick)
          .semantics { stateDescription = if (v.enabled) "Available" else "Unavailable: ${v.subtitle}" }
          .padding(20.dp),
      verticalAlignment = Alignment.CenterVertically,
  ) {
    val dim = if (v.enabled) 1f else 0.45f
    Box(
        Modifier.size(56.dp).alpha(dim).background(accent.copy(alpha = 0.25f), CircleShape),
        contentAlignment = Alignment.Center,
    ) {
      if (v.busy || s.live.phase == LivePhase.CONNECTING || s.live.phase == LivePhase.RECONNECTING) {
        CircularProgressIndicator(Modifier.size(28.dp), color = accent, strokeWidth = 3.dp)
      } else {
        Icon(Icons.Filled.GraphicEq, contentDescription = null, tint = accent, modifier = Modifier.size(32.dp))
      }
    }
    Spacer(Modifier.width(16.dp))
    Column(Modifier.weight(1f)) {
      Text(v.title, fontSize = 22.sp, fontWeight = FontWeight.Bold, modifier = Modifier.alpha(dim))
      Text(v.subtitle, color = if (v.problem) Warn else MaterialTheme.colorScheme.onSurfaceVariant)
    }
  }
}

@Composable
private fun HomeTile(modifier: Modifier, v: TileView, icon: ImageVector, flash: Boolean, onClick: () -> Unit) {
  val dim = if (v.enabled) 1f else 0.45f
  Column(
      modifier
          .heightIn(min = 132.dp)
          .background(MaterialTheme.colorScheme.surface, RoundedCornerShape(20.dp))
          .border(if (flash) 2.dp else 0.dp, if (flash) Warn else Color.Transparent, RoundedCornerShape(20.dp))
          // Still clickable when blocked: a tap says why instead of doing nothing.
          .clickable(role = Role.Button, onClick = onClick)
          .semantics { stateDescription = if (v.enabled) "Available" else "Unavailable: ${v.subtitle}" }
          .padding(16.dp),
      verticalArrangement = Arrangement.SpaceBetween,
  ) {
    if (v.busy) CircularProgressIndicator(Modifier.size(26.dp), color = Sky, strokeWidth = 3.dp)
    else Icon(icon, contentDescription = null, tint = Sky, modifier = Modifier.size(28.dp).alpha(dim))
    Spacer(Modifier.height(10.dp))
    Column {
      Text(v.title, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.alpha(dim))
      Text(
          v.subtitle,
          fontSize = 13.sp,
          color = if (v.problem) Warn else MaterialTheme.colorScheme.onSurfaceVariant,
          maxLines = 4,
          overflow = TextOverflow.Ellipsis,
      )
    }
  }
}

@Composable
fun Banner(title: String, body: String, color: Color, button: String, onClick: () -> Unit) {
  Card(
      colors = CardDefaults.cardColors(containerColor = color.copy(alpha = 0.14f)),
      shape = RoundedCornerShape(16.dp),
  ) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
      Column(Modifier.weight(1f)) {
        Text(title, fontWeight = FontWeight.SemiBold, color = color)
        Text(body, fontSize = 14.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
      }
      TextButton(onClick = onClick) { Text(button, color = color) }
    }
  }
}

@Composable
fun InfoCard(title: String, body: String) {
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp)) {
      Text(title, fontWeight = FontWeight.SemiBold)
      Spacer(Modifier.height(4.dp))
      Text(body, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
  }
}

/** Ask any AI: pick who answers, the wake word switch, and the last question and answer. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun AskPanel(s: UiState, actions: UiActions) {
  val a = s.assist
  if (a.choices.isEmpty() && a.wake == "off" && a.answer.isEmpty()) return
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Text("Ask any AI", fontWeight = FontWeight.SemiBold)
      if (a.choices.isNotEmpty()) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
          for (c in a.choices) {
            FilterChip(selected = c.name == a.current, onClick = { actions.cmd("ai:${c.name}") }, label = { Text(c.say.replaceFirstChar { it.uppercase() }) })
          }
        }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        val on = a.wake != "off"
        Column(Modifier.weight(1f)) {
          Text("Wake word", fontSize = 15.sp)
          Text(
              when {
                a.wake == "listening" && a.phrase.isNotEmpty() -> "Say \"${a.phrase}\", then your question. Uses the phone's own mic."
                a.wake == "listening" -> "Listening on the phone's own mic."
                a.wake == "off" -> "Off. You can still say \"ask Claude ...\" to the glasses."
                else -> a.wake.replaceFirstChar { it.uppercase() } + "."
              },
              fontSize = 12.sp,
              color = MaterialTheme.colorScheme.onSurfaceVariant,
          )
        }
        Switch(checked = on, onCheckedChange = { actions.cmd(if (it) "wake:on" else "wake:off") })
      }
      if (a.busy.isNotEmpty()) Text(a.busy, color = Sky, fontSize = 13.sp)
      if (a.heard.isNotEmpty()) {
        Row {
          Text("You", color = Sky, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(56.dp))
          Text(a.heard, fontSize = 15.sp)
        }
      }
      if (a.answer.isNotEmpty()) {
        Row {
          Text(a.who.ifEmpty { "AI" }, color = Good, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(56.dp))
          SelectionContainer { Text(a.answer, fontSize = 15.sp) }
        }
      }
    }
  }
}

/** New phone photos and screenshots go to List It's inbox folder, only while this is on. */
@Composable
private fun ShotsPanel(s: UiState, actions: UiActions) {
  val sh = s.shots
  val folder = sh.folder.ifEmpty { "List It Inbox" }
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
          Text("Send new photos to List It", fontWeight = FontWeight.SemiBold)
          Text(
              if (sh.on) "Photos and screenshots you take from now on go to \"$folder\" in your Google Drive. Older pictures and other apps' images are never sent."
              else "Off. When on, only photos and screenshots you take after turning it on are sent to \"$folder\".",
              fontSize = 12.sp,
              color = MaterialTheme.colorScheme.onSurfaceVariant,
          )
        }
        Switch(
            checked = sh.on,
            onCheckedChange = {
              actions.cmd(if (it) "shots:on" else "shots:off")
              if (it && !sh.allowed) actions.fix(com.mikebever.glassesbridge.core.Fix.ALLOW_PHOTOS)
            },
        )
      }
      if (sh.on && !sh.allowed) {
        OutlinedButton(onClick = { actions.fix(com.mikebever.glassesbridge.core.Fix.ALLOW_PHOTOS) }) { Text("Allow photo access") }
      }
      if (sh.on || sh.sent > 0) {
        Text(
            buildString {
              append("Sent: ${sh.sent}")
              if (sh.waiting > 0) append(" · waiting: ${sh.waiting}")
            },
            fontSize = 13.sp,
        )
      }
      if (sh.note.isNotBlank()) Text(sh.note, color = Warn, fontSize = 13.sp)
    }
  }
}

@Composable
private fun LivePanel(s: UiState, actions: UiActions) {
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Live", fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
        if (s.live.route.isNotEmpty()) {
          Text("Audio: ${s.live.route}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
      }
      if (s.live.note.isNotBlank()) Text(s.live.note, color = Warn, fontSize = 13.sp)
      if (s.live.transcript.isEmpty()) {
        Text("Say something. What you say and Gemini's answers show here.", color = MaterialTheme.colorScheme.onSurfaceVariant)
      }
      SelectionContainer {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
          for (line in s.live.transcript.takeLast(30)) {
            val (who, color) =
                when (line.role) {
                  "user" -> "You" to Sky
                  "tool" -> "Tool" to Warn
                  else -> "Gemini" to Good
                }
            Row {
              Text(who, color = color, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(56.dp))
              Text(line.text, fontSize = 15.sp)
            }
          }
        }
      }
      Button(
          onClick = { actions.tile(MainActivity.TILE_LIVE) },
          colors = ButtonDefaults.buttonColors(containerColor = LiveRed),
          modifier = Modifier.fillMaxWidth(),
      ) {
        Text("End Live")
      }
      Text(
          "Or say \"stop live\", or hold the capture button.",
          fontSize = 12.sp,
          color = MaterialTheme.colorScheme.onSurfaceVariant,
      )
    }
  }
}

@Composable
private fun ModulePanel(s: UiState, actions: UiActions) {
  val m = s.module
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Text(m.title.ifBlank { m.module.ifBlank { "Working" } }, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
      Text(phaseWords(m.phase).replaceFirstChar { it.uppercase() }, color = Sky)
      if (m.phase == "capture" && m.maxPhotos > 0) {
        Text("Photos: ${m.photos} (${m.minPhotos} to ${m.maxPhotos}). Say \"photo\" or press the capture button.")
      }
      if (m.status.isNotBlank()) Text(m.status, color = MaterialTheme.colorScheme.onSurfaceVariant)
      if (m.transcript.isNotBlank()) Text("You said: ${m.transcript}", fontSize = 14.sp)
      if (m.question.isNotBlank()) {
        Text(m.question, fontWeight = FontWeight.SemiBold)
        m.options.forEachIndexed { i, o -> Text("${i + 1}. $o", fontSize = 14.sp) }
        if (m.options.isNotEmpty()) {
          Text("Answer out loud, e.g. \"the first one\".", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
      }
      if (m.said.isNotEmpty()) {
        Column(
            Modifier.fillMaxWidth()
                .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(12.dp))
                .padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
          m.said.takeLast(4).forEach { Text(it, fontSize = 14.sp) }
        }
      }
      if (m.hint.isNotBlank()) Text(m.hint, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
      if (m.phase == "readback" || m.phase == "confirm_go") {
        Text(
            "To approve, say \"go\" and then \"yes\". Buttons can't approve anything.",
            fontSize = 13.sp,
            color = Warn,
        )
      }
      Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton(onClick = { actions.cmd("repeat") }) { Text("Repeat") }
        OutlinedButton(onClick = { actions.cmd("status") }) { Text("Status") }
        OutlinedButton(onClick = { actions.cmd("cancel") }) { Text("Cancel") }
      }
    }
  }
}

@Composable
private fun ReadPanel(s: UiState) {
  val r = s.read
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Text("Read screen", fontWeight = FontWeight.SemiBold)
      when (r.phase) {
        ReadPhase.STARTING_VIDEO -> Text("Starting the glasses camera...", color = Sky)
        ReadPhase.READING -> Text("Reading. Hold still for two seconds.", color = Sky)
        ReadPhase.DONE -> SelectionContainer { Text(r.text, fontSize = 16.sp) }
        ReadPhase.FAILED -> Text(r.error, color = Bad)
        ReadPhase.IDLE -> Unit
      }
    }
  }
}
