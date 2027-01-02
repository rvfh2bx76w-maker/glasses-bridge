package com.mikebever.glassesbridge.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CameraAlt
import androidx.compose.material.icons.filled.DesktopWindows
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mikebever.glassesbridge.core.AiChatDetail
import com.mikebever.glassesbridge.core.AiChatMessage
import com.mikebever.glassesbridge.core.AiChatSummary
import com.mikebever.glassesbridge.core.AiHub
import com.mikebever.glassesbridge.core.AiProviderApp
import com.mikebever.glassesbridge.service.BridgeEngine
import com.mikebever.glassesbridge.service.UiState
import org.json.JSONObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AiScreen(
    s: UiState,
    installedApps: Set<String>,
    actions: UiActions,
    onOpenSetup: () -> Unit,
) {
  var selectedProject by remember { mutableStateOf("") }
  LaunchedEffect(s.control) {
    actions.aiAction(BridgeEngine.ACTION_AI_REFRESH)
  }

  val hub = s.aiHub
  val nowSec = System.currentTimeMillis() / 1000L
  val filteredChats =
      if (selectedProject.isBlank()) hub.chats
      else hub.chats.filter { it.project.equals(selectedProject, ignoreCase = true) }

  Scaffold(
      containerColor = MaterialTheme.colorScheme.background,
      topBar = {
        TopAppBar(
            title = {
              Column {
                Text("AI", fontWeight = FontWeight.SemiBold)
                Text(
                    if (hub.heliosOnline) "Helios Antigravity live" else "EVO-X1 saved chats",
                    fontSize = 12.sp,
                    color = if (hub.heliosOnline) Good else MaterialTheme.colorScheme.onSurfaceVariant,
                )
              }
            },
            actions = {
              IconButton(onClick = { actions.aiAction(BridgeEngine.ACTION_AI_REFRESH) }) {
                Icon(Icons.Filled.Refresh, contentDescription = "Refresh chats")
              }
              IconButton(onClick = onOpenSetup) {
                Icon(Icons.Filled.Settings, contentDescription = "Setup")
              }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
        )
      },
  ) { pad ->
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(pad).padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
      if (hub.error.isNotBlank()) {
        item {
          Card(colors = CardDefaults.cardColors(containerColor = Bad.copy(alpha = 0.14f)), shape = RoundedCornerShape(14.dp)) {
            Text(hub.error, color = Bad, fontSize = 13.sp, modifier = Modifier.padding(12.dp))
          }
        }
      }

      // 1. Subscription provider tiles: Antigravity, Gemini, and Claude (Claude + Claude Duet)
      item {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
          Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            ProviderTile(
                Modifier.weight(1f),
                AiHub.ANTIGRAVITY,
                installed = AiHub.ANTIGRAVITY.pkg in installedApps,
                accent = Sky,
                onClick = { actions.openApp(AiHub.ANTIGRAVITY.pkg) },
            )
            ProviderTile(
                Modifier.weight(1f),
                AiHub.GEMINI,
                installed = AiHub.GEMINI.pkg in installedApps,
                accent = Good,
                onClick = { actions.openApp(AiHub.GEMINI.pkg) },
            )
          }

          // Claude grouped tile holding Claude and Claude Duet
          Card(
              colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
              shape = RoundedCornerShape(18.dp),
          ) {
            Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
              Text("Claude", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.onSurfaceVariant)
              Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                ProviderSubTile(
                    Modifier.weight(1f),
                    AiHub.CLAUDE,
                    installed = AiHub.CLAUDE.pkg in installedApps,
                    onClick = { actions.openApp(AiHub.CLAUDE.pkg) },
                )
                ProviderSubTile(
                    Modifier.weight(1f),
                    AiHub.CLAUDE_DUET,
                    installed = AiHub.CLAUDE_DUET.pkg in installedApps,
                    onClick = { actions.openApp(AiHub.CLAUDE_DUET.pkg) },
                )
              }
            }
          }

          // Quick voice & feel-test row: Talk to Claude + Chrome Remote Desktop
          Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            val talking = hub.activeVoiceChatKey.isNotBlank()
            Button(
                onClick = {
                  if (talking) {
                    actions.aiAction(BridgeEngine.ACTION_AI_TALK_STOP)
                  } else {
                    actions.aiAction(
                        BridgeEngine.ACTION_AI_TALK,
                        JSONObject().put("source", "glasses").put("id", "").put("assistant", "claude").toString(),
                    )
                  }
                },
                colors = ButtonDefaults.buttonColors(containerColor = if (talking) LiveRed else Sky),
                modifier = Modifier.weight(1f),
            ) {
              Icon(if (talking) Icons.Filled.Stop else Icons.Filled.Mic, contentDescription = null, modifier = Modifier.size(18.dp))
              Spacer(Modifier.width(6.dp))
              Text(if (talking) "Stop voice chat" else "Talk to Claude")
            }
            OutlinedButton(
                onClick = { actions.openApp(AiHub.REMOTE_DESKTOP.pkg) },
            ) {
              Icon(Icons.Filled.DesktopWindows, contentDescription = null, modifier = Modifier.size(18.dp))
              Spacer(Modifier.width(6.dp))
              Text("Desktop")
            }
          }
        }
      }

      // 2. Recent projects at the top
      if (hub.projects.isNotEmpty()) {
        item {
          Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
              Text("Recent projects", fontWeight = FontWeight.SemiBold, fontSize = 15.sp, modifier = Modifier.weight(1f))
              if (selectedProject.isNotBlank()) {
                OutlinedButton(
                    onClick = {
                      val proj = hub.projects.firstOrNull { it.name.equals(selectedProject, ignoreCase = true) }
                      val asst = if (proj?.app == "antigravity") "antigravity" else "claude"
                      actions.aiAction(
                          BridgeEngine.ACTION_AI_NEW,
                          JSONObject().put("assistant", asst).put("project", proj?.id?.ifBlank { selectedProject } ?: selectedProject).toString(),
                      )
                    },
                ) {
                  Icon(Icons.Filled.Add, contentDescription = null, modifier = Modifier.size(16.dp))
                  Spacer(Modifier.width(4.dp))
                  Text("New chat", fontSize = 12.sp)
                }
              }
            }
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
              FilterChip(
                  selected = selectedProject.isBlank(),
                  onClick = { selectedProject = "" },
                  label = { Text("All") },
              )
              for (p in hub.projects) {
                FilterChip(
                    selected = selectedProject.equals(p.name, ignoreCase = true),
                    onClick = { selectedProject = if (selectedProject.equals(p.name, ignoreCase = true)) "" else p.name },
                    label = { Text(p.name, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                )
              }
            }
          }
        }
      }

      // 3. Recent single chats ordered by last message sent or received
      item {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
          Text("Recent chats", fontWeight = FontWeight.SemiBold, fontSize = 15.sp, modifier = Modifier.weight(1f))
          if (hub.loading) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Sky)
        }
      }

      if (filteredChats.isEmpty() && !hub.loading) {
        item {
          InfoCard(
              "No chats yet",
              "Tap Talk to Claude above, say \"ask Claude ...\" through your glasses, or open a project to start a chat.",
          )
        }
      } else {
        items(filteredChats, key = { "${it.source}:${it.id}" }) { chat ->
          ChatRow(chat, nowSec) {
            if (chat.canReply) {
              actions.aiAction(BridgeEngine.ACTION_AI_OPEN, "${chat.source}|${chat.id}")
            } else {
              val pkg = if (chat.app.startsWith("claude")) AiHub.CLAUDE.pkg else AiHub.ANTIGRAVITY.pkg
              actions.openApp(pkg)
            }
          }
        }
      }

      item { Spacer(Modifier.height(24.dp)) }
    }
  }
}

@Composable
private fun ProviderTile(
    modifier: Modifier,
    app: AiProviderApp,
    installed: Boolean,
    accent: Color,
    onClick: () -> Unit,
) {
  Column(
      modifier
          .background(MaterialTheme.colorScheme.surface, RoundedCornerShape(18.dp))
          .clickable(onClick = onClick)
          .padding(14.dp),
      verticalArrangement = Arrangement.spacedBy(6.dp),
  ) {
    Row(verticalAlignment = Alignment.CenterVertically) {
      Icon(Icons.Filled.AutoAwesome, contentDescription = null, tint = accent, modifier = Modifier.size(20.dp))
      Spacer(Modifier.weight(1f))
      Box(Modifier.size(8.dp).background(if (installed) Good else Warn, CircleShape))
    }
    Text(app.label, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
    Text(
        if (installed) app.subtitle else "Tap to install",
        fontSize = 12.sp,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
  }
}

@Composable
private fun ProviderSubTile(
    modifier: Modifier,
    app: AiProviderApp,
    installed: Boolean,
    onClick: () -> Unit,
) {
  Column(
      modifier
          .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(14.dp))
          .clickable(onClick = onClick)
          .padding(12.dp),
      verticalArrangement = Arrangement.spacedBy(4.dp),
  ) {
    Row(verticalAlignment = Alignment.CenterVertically) {
      Text(app.label, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f), maxLines = 1)
      Box(Modifier.size(7.dp).background(if (installed) Good else Warn, CircleShape))
    }
    Text(
        if (installed) app.subtitle else "Tap to install",
        fontSize = 12.sp,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
  }
}

@Composable
private fun ChatRow(chat: AiChatSummary, nowSec: Long, onClick: () -> Unit) {
  val age = AiHub.formatAge(chat.updated, nowSec)
  val badgeColor =
      when (chat.app.lowercase()) {
        "antigravity" -> Sky
        "claude", "claude-code", "claude-duet" -> Color(0xFFF59E0B)
        "gemini", "gemini-live" -> Good
        else -> MaterialTheme.colorScheme.secondary
      }
  Card(
      colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
      shape = RoundedCornerShape(16.dp),
      modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
  ) {
    Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
      Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(
            AiHub.appLabel(chat.app),
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = badgeColor,
            modifier =
                Modifier.background(badgeColor.copy(alpha = 0.16f), RoundedCornerShape(8.dp))
                    .padding(horizontal = 7.dp, vertical = 2.dp),
        )
        if (chat.project.isNotBlank()) {
          Spacer(Modifier.width(6.dp))
          Text(
              chat.project,
              fontSize = 11.sp,
              color = MaterialTheme.colorScheme.onSurfaceVariant,
              maxLines = 1,
              overflow = TextOverflow.Ellipsis,
              modifier = Modifier.weight(1f, fill = false),
          )
        }
        Spacer(Modifier.weight(1f))
        if (age.isNotBlank()) {
          Text(age, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
      }
      Text(chat.title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
      if (chat.preview.isNotBlank()) {
        Text(
            chat.preview,
            fontSize = 13.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
      }
    }
  }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AiChatDetailScreen(
    chat: AiChatDetail,
    s: UiState,
    actions: UiActions,
    onBack: () -> Unit,
) {
  val hub = s.aiHub
  var draft by remember(chat.id) { mutableStateOf("") }
  var attachPhoto by remember(chat.id) { mutableStateOf(false) }
  val key = "${chat.source}|${chat.id}"
  val talkingHere = hub.activeVoiceChatKey == key

  Scaffold(
      containerColor = MaterialTheme.colorScheme.background,
      topBar = {
        TopAppBar(
            navigationIcon = {
              IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
              }
            },
            title = {
              Column {
                Text(chat.title, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(
                    buildString {
                      append(AiHub.appLabel(chat.app))
                      if (chat.project.isNotBlank()) append(" · ${chat.project}")
                    },
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                )
              }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
        )
      },
  ) { pad ->
    Column(Modifier.fillMaxSize().padding(pad).padding(horizontal = 16.dp)) {
      // Talk through glasses bar
      Button(
          onClick = {
            if (talkingHere) {
              actions.aiAction(BridgeEngine.ACTION_AI_TALK_STOP)
            } else {
              actions.aiAction(
                  BridgeEngine.ACTION_AI_TALK,
                  JSONObject()
                      .put("source", chat.source)
                      .put("id", chat.id)
                      .put("assistant", chat.assistant.ifBlank { chat.app })
                      .put("title", chat.title)
                      .toString(),
              )
            }
          },
          colors = ButtonDefaults.buttonColors(containerColor = if (talkingHere) LiveRed else Sky),
          modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
      ) {
        Icon(if (talkingHere) Icons.Filled.Stop else Icons.Filled.Mic, contentDescription = null, modifier = Modifier.size(18.dp))
        Spacer(Modifier.width(8.dp))
        Text(if (talkingHere) "Listening on glasses — tap to stop" else "Talk through glasses")
      }

      if (hub.replyBusy.isNotBlank()) {
        Text(hub.replyBusy, color = Sky, fontSize = 13.sp, modifier = Modifier.padding(bottom = 6.dp))
      }
      if (hub.error.isNotBlank()) {
        Text(hub.error, color = Bad, fontSize = 13.sp, modifier = Modifier.padding(bottom = 6.dp))
      }

      LazyColumn(
          modifier = Modifier.weight(1f).fillMaxWidth(),
          verticalArrangement = Arrangement.spacedBy(8.dp),
      ) {
        if (chat.messages.isEmpty()) {
          item {
            InfoCard(
                "Ready",
                "Tap Talk through glasses above or type a follow-up below. Press the glasses capture button while talking to snap a photo into this chat.",
            )
          }
        } else {
          items(chat.messages.size) { idx ->
            MessageBubble(chat.messages[idx])
          }
        }
      }

      // Composer row: optional glasses photo toggle + text field + Send
      Row(
          modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp),
          verticalAlignment = Alignment.CenterVertically,
          horizontalArrangement = Arrangement.spacedBy(8.dp),
      ) {
        IconButton(
            onClick = { attachPhoto = !attachPhoto },
            modifier =
                Modifier.background(
                    if (attachPhoto) Sky.copy(alpha = 0.25f) else MaterialTheme.colorScheme.surface,
                    RoundedCornerShape(12.dp),
                ).border(1.dp, if (attachPhoto) Sky else Color.Transparent, RoundedCornerShape(12.dp)),
        ) {
          Icon(
              Icons.Filled.CameraAlt,
              contentDescription = "Attach glasses photo",
              tint = if (attachPhoto) Sky else MaterialTheme.colorScheme.onSurfaceVariant,
          )
        }
        OutlinedTextField(
            value = draft,
            onValueChange = { draft = it },
            placeholder = { Text(if (attachPhoto) "Ask about the glasses photo..." else "Follow up...") },
            singleLine = false,
            maxLines = 3,
            modifier = Modifier.weight(1f),
        )
        IconButton(
            enabled = draft.isNotBlank() && hub.replyBusy.isBlank(),
            onClick = {
              val msg = draft.trim()
              if (msg.isNotEmpty()) {
                actions.aiAction(
                    BridgeEngine.ACTION_AI_REPLY,
                    JSONObject()
                        .put("source", chat.source)
                        .put("id", chat.id)
                        .put("text", msg)
                        .put("take_photo", attachPhoto)
                        .put("assistant", chat.assistant.ifBlank { chat.app })
                        .put("speak", false)
                        .toString(),
                )
                draft = ""
                attachPhoto = false
              }
            },
        ) {
          Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send", tint = Sky)
        }
      }
    }
  }
}

@Composable
private fun MessageBubble(m: AiChatMessage) {
  val isUser = m.role == "user"
  val bg = if (isUser) Sky.copy(alpha = 0.18f) else MaterialTheme.colorScheme.surface
  Column(
      modifier = Modifier.fillMaxWidth(),
      horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
  ) {
    Column(
        modifier =
            Modifier.fillMaxWidth(0.9f)
                .background(bg, RoundedCornerShape(14.dp))
                .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
      Text(
          if (isUser) "You" else AiHub.appLabel(m.assistant.ifBlank { "AI" }),
          fontSize = 11.sp,
          fontWeight = FontWeight.SemiBold,
          color = if (isUser) Sky else Good,
      )
      if (m.photo.isNotBlank()) {
        Text("Glasses photo attached", fontSize = 11.sp, color = Warn, fontWeight = FontWeight.Medium)
      }
      if (m.text.isNotBlank()) {
        SelectionContainer { Text(m.text, fontSize = 14.sp) }
      }
    }
  }
}
