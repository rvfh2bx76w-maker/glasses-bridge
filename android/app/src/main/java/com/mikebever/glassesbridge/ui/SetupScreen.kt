package com.mikebever.glassesbridge.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.Info
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mikebever.glassesbridge.BuildConfig
import com.mikebever.glassesbridge.core.Fix
import com.mikebever.glassesbridge.core.HomeModel
import com.mikebever.glassesbridge.core.SetupItem
import com.mikebever.glassesbridge.service.Prefs
import com.mikebever.glassesbridge.service.UiState

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SetupScreen(s: UiState, items: List<SetupItem>, prefs: Prefs, actions: UiActions, onBack: () -> Unit) {
  Scaffold(
      containerColor = MaterialTheme.colorScheme.background,
      topBar = {
        TopAppBar(
            title = { Text("Setup") },
            navigationIcon = {
              IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") }
            },
            actions = { OutlinedButton(onClick = actions::refresh) { Text("Check again") } },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
        )
      },
  ) { pad ->
    Column(
        Modifier.fillMaxSize().padding(pad).imePadding().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
      val summary = HomeModel.summary(items)
      Text(
          if (summary.ready) summary.headline else summary.headline + ". Each button fixes one thing.",
          color = MaterialTheme.colorScheme.onSurfaceVariant,
      )
      Section {
        items.forEachIndexed { i, item ->
          CheckRow(item, actions)
          if (i < items.lastIndex) Spacer(Modifier.height(4.dp))
        }
      }
      SettingsCard(s, prefs, actions)
      Section {
        Text("Glasses", fontWeight = FontWeight.SemiBold)
        Text(
            "Session: ${s.glasses.session} · Video: ${s.glasses.video} · Voice: ${if (s.glasses.speech) "on" else "off"} · Buttons: ${if (s.glasses.inputs) "on" else "off"}",
            fontSize = 13.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (s.glasses.updateNeeded) Text("The glasses need a firmware update in Meta AI.", color = Warn)
        OutlinedButton(onClick = actions::restartGlasses) { Text("Restart glasses link") }
        Text(
            "Use it if video won't start (for example after the phone restarted).",
            fontSize = 12.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
      }
      Section {
        Text("Background service", fontWeight = FontWeight.SemiBold)
        Text(
            if (s.running) "Running. It keeps the glasses and EVO-X1 connected with the screen off."
            else "Stopped.",
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (s.running) OutlinedButton(onClick = actions::stopService) { Text("Stop Glasses Bridge") }
        else Button(onClick = actions::startService) { Text("Start Glasses Bridge") }
      }
      Text(
          "Glasses Bridge ${BuildConfig.VERSION_NAME}" + if (s.server.version.isNotBlank()) " · server ${s.server.version}" else "",
          fontSize = 12.sp,
          color = MaterialTheme.colorScheme.onSurfaceVariant,
      )
      Spacer(Modifier.height(24.dp))
    }
  }
}

@Composable
private fun Section(content: @Composable () -> Unit) {
  Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), shape = RoundedCornerShape(16.dp)) {
    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) { content() }
  }
}

@Composable
private fun CheckRow(item: SetupItem, actions: UiActions) {
  Row(verticalAlignment = Alignment.CenterVertically) {
    val (icon, tint) =
        when {
          item.ok -> Icons.Filled.CheckCircle to Good
          item.required -> Icons.Filled.Error to Bad
          else -> Icons.Filled.Info to Warn
        }
    Icon(icon, contentDescription = if (item.ok) "OK" else "Needs fixing", tint = tint, modifier = Modifier.size(22.dp))
    Spacer(Modifier.width(12.dp))
    Column(Modifier.weight(1f)) {
      Text(item.title, fontWeight = FontWeight.Medium)
      Text(item.detail, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
    if (!item.ok && item.fix != Fix.NONE) {
      Spacer(Modifier.width(8.dp))
      Button(onClick = { actions.fix(item.fix) }) { Text(item.fixLabel) }
    }
  }
}

@Composable
private fun SettingsCard(s: UiState, prefs: Prefs, actions: UiActions) {
  var url by remember { mutableStateOf(prefs.serverUrl) }
  var token by remember { mutableStateOf("") }
  var handsFree by remember { mutableStateOf(prefs.handsFree) }
  var message by remember { mutableStateOf("") }
  val hasToken = remember(s.errorId, message) { prefs.token.isNotEmpty() }
  Section {
    Text("Server", fontWeight = FontWeight.SemiBold)
    OutlinedTextField(
        value = url,
        onValueChange = { url = it },
        label = { Text("EVO-X1 address") },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        modifier = Modifier.fillMaxWidth(),
    )
    OutlinedTextField(
        value = token,
        onValueChange = { token = it },
        label = { Text(if (hasToken) "Device token (saved; type to replace)" else "Device token (optional)") },
        singleLine = true,
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
        modifier = Modifier.fillMaxWidth(),
    )
    Row(verticalAlignment = Alignment.CenterVertically) {
      Column(Modifier.weight(1f)) {
        Text("Hands-free")
        Text(
            "Glasses buttons and voice commands (\"go live\") while idle.",
            fontSize = 12.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
      }
      Switch(checked = handsFree, onCheckedChange = { handsFree = it })
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
      Button(
          onClick = {
            val err = actions.saveSettings(url, token.ifEmpty { null }, handsFree)
            message = err ?: "Saved. Reconnecting..."
            if (err == null) {
              token = ""
              prefs.serverUrl.let { url = it }
            }
          }) {
            Text("Save")
          }
      if (hasToken) {
        OutlinedButton(
            onClick = {
              actions.saveSettings(url, "", handsFree)
              message = "Token removed."
            }) {
              Text("Remove token")
            }
      }
    }
    if (message.isNotEmpty()) Text(message, fontSize = 13.sp, color = Sky)
  }
}
