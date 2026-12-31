package com.mikebever.glassesbridge.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Sell
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.automirrored.filled.TextSnippet
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mikebever.glassesbridge.MainActivity
import com.mikebever.glassesbridge.core.Registration
import com.mikebever.glassesbridge.core.SetupChecklist
import com.mikebever.glassesbridge.core.SetupItem
import com.mikebever.glassesbridge.service.Bridge
import com.mikebever.glassesbridge.service.LinkStatus
import com.mikebever.glassesbridge.service.LivePhase
import com.mikebever.glassesbridge.service.ReadPhase
import com.mikebever.glassesbridge.service.UiState

private const val LIST_IT = "list-it"
private const val MAKE_A_PART = "make-a-part"

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MainScreen(s: UiState, items: List<SetupItem>, actions: UiActions, onOpenSetup: () -> Unit) {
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
    Column(
        Modifier.fillMaxSize().padding(pad).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
      StatusStrip(s, onOpenSetup)

      val blocking = SetupChecklist.blocking(items)
      if (blocking.isNotEmpty()) {
        Banner(
            title = if (blocking.size == 1) "1 thing to set up" else "${blocking.size} things to set up",
            body = blocking.first().title + ": " + blocking.first().detail,
            color = Warn,
            button = "Open Setup",
            onClick = onOpenSetup,
        )
      }
      if (s.error.isNotBlank()) {
        Banner(title = "Problem", body = s.error, color = Bad, button = "Dismiss", onClick = { Bridge.clearError(s.errorId) })
      }
      if (!s.running) {
        Banner(
            title = "Glasses Bridge is stopped",
            body = "Nothing is connected right now.",
            color = Sky,
            button = "Start",
            onClick = actions::startService,
        )
      }

      LiveTile(s) { actions.tile(MainActivity.TILE_LIVE) }
      Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Tile(
            Modifier.weight(1f),
            "Read screen",
            readSubtitle(s),
            Icons.AutoMirrored.Filled.TextSnippet,
            busy = s.read.phase == ReadPhase.STARTING_VIDEO || s.read.phase == ReadPhase.READING,
        ) { actions.tile(MainActivity.TILE_READ) }
        Tile(
            Modifier.weight(1f),
            s.modules[LIST_IT] ?: "List it",
            moduleSubtitle(s, LIST_IT, "Photos + a description, ready to post"),
            Icons.Filled.Sell,
            busy = isStarting(s, LIST_IT),
        ) { actions.tile(LIST_IT) }
      }
      Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Tile(
            Modifier.weight(1f),
            s.modules[MAKE_A_PART] ?: "Make a part",
            moduleSubtitle(s, MAKE_A_PART, "Measure, design, print"),
            Icons.Filled.Build,
            busy = isStarting(s, MAKE_A_PART),
        ) { actions.tile(MAKE_A_PART) }
        Spacer(Modifier.weight(1f))
      }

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
      Spacer(Modifier.height(24.dp))
    }
  }
}

private fun isStarting(s: UiState, id: String): Boolean =
    s.module.starting.isNotEmpty() && s.module.starting == (s.modules[id] ?: id) && s.module.phase == "idle"

private fun readSubtitle(s: UiState): String =
    when (s.read.phase) {
      ReadPhase.IDLE -> "Read the text you're looking at"
      ReadPhase.STARTING_VIDEO -> "Starting the glasses camera..."
      ReadPhase.READING -> "Hold still, reading..."
      ReadPhase.DONE -> "Done. Tap to read again"
      ReadPhase.FAILED -> "Didn't work. Tap to try again"
    }

private fun moduleSubtitle(s: UiState, id: String, idle: String): String =
    when {
      s.module.module == id && s.module.phase != "idle" -> "In progress: " + phaseWords(s.module.phase)
      isStarting(s, id) -> "Starting..."
      else -> idle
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
private fun StatusStrip(s: UiState, onClick: () -> Unit) {
  Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
    val g = s.glasses
    val glassesText =
        when {
          g.connected && g.battery != null -> "Connected · ${g.battery}%"
          g.connected -> "Connected"
          else -> "Not connected"
        }
    Pill(Modifier.weight(1f), "Glasses", glassesText, if (g.connected) Good else Bad, onClick)
    val (serverText, serverColor) =
        when (s.control) {
          LinkStatus.UP -> "Connected" to Good
          LinkStatus.CONNECTING -> "Connecting" to Warn
          LinkStatus.DOWN -> "Offline" to Bad
          LinkStatus.OFF -> "Off" to Bad
        }
    Pill(Modifier.weight(1f), "Server", serverText, serverColor, onClick)
    val (metaText, metaColor) =
        when (g.registration) {
          Registration.REGISTERED -> (if (g.devMode) "Ready (dev)" else "Ready") to Good
          Registration.REGISTERING -> "Connecting" to Warn
          Registration.UNAVAILABLE -> "Not installed" to Bad
          Registration.NOT_STARTED -> "Needs Bluetooth" to Bad
          else -> "Not connected" to Bad
        }
    Pill(Modifier.weight(1f), "Meta AI", metaText, metaColor, onClick)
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
private fun LiveTile(s: UiState, onClick: () -> Unit) {
  val on = s.live.phase != LivePhase.OFF
  val (subtitle, accent) =
      when (s.live.phase) {
        LivePhase.OFF -> "Talk with Gemini about what you see. Or say \"go live\"." to Sky
        LivePhase.CONNECTING -> "Connecting..." to Warn
        LivePhase.READY ->
            (if (s.live.speaking) "Gemini is talking. Tap to end Live." else "Listening. Tap to end Live.") to LiveRed
        LivePhase.RECONNECTING -> "Reconnecting..." to Warn
      }
  Row(
      Modifier.fillMaxWidth()
          .background(if (on) accent.copy(alpha = 0.18f) else MaterialTheme.colorScheme.surface, RoundedCornerShape(20.dp))
          .border(if (on) 2.dp else 0.dp, if (on) accent else Color.Transparent, RoundedCornerShape(20.dp))
          .clickable(onClick = onClick)
          .padding(20.dp),
      verticalAlignment = Alignment.CenterVertically,
  ) {
    Box(Modifier.size(56.dp).background(accent.copy(alpha = 0.25f), CircleShape), contentAlignment = Alignment.Center) {
      if (s.live.phase == LivePhase.CONNECTING || s.live.phase == LivePhase.RECONNECTING) {
        CircularProgressIndicator(Modifier.size(28.dp), color = accent, strokeWidth = 3.dp)
      } else {
        Icon(Icons.Filled.GraphicEq, contentDescription = null, tint = accent, modifier = Modifier.size(32.dp))
      }
    }
    Spacer(Modifier.width(16.dp))
    Column(Modifier.weight(1f)) {
      Text(if (on) "Live is on" else "Live", fontSize = 22.sp, fontWeight = FontWeight.Bold)
      Text(subtitle, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
  }
}

@Composable
private fun Tile(
    modifier: Modifier,
    title: String,
    subtitle: String,
    icon: ImageVector,
    busy: Boolean,
    onClick: () -> Unit,
) {
  Column(
      modifier
          .height(132.dp)
          .background(MaterialTheme.colorScheme.surface, RoundedCornerShape(20.dp))
          .clickable(onClick = onClick)
          .padding(16.dp),
      verticalArrangement = Arrangement.SpaceBetween,
  ) {
    if (busy) CircularProgressIndicator(Modifier.size(26.dp), color = Sky, strokeWidth = 3.dp)
    else Icon(icon, contentDescription = null, tint = Sky, modifier = Modifier.size(28.dp))
    Column {
      Text(title, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
      Text(
          subtitle,
          fontSize = 13.sp,
          color = MaterialTheme.colorScheme.onSurfaceVariant,
          maxLines = 2,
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
    Row(Modifier.fillMaxWidth().padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
      Column(Modifier.weight(1f)) {
        Text(title, fontWeight = FontWeight.SemiBold, color = color)
        Text(body, fontSize = 14.sp)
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
