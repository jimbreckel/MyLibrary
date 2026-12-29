package com.mylibrary.video.ui

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.video.BuildConfig
import com.mylibrary.video.data.HiddenPhoneVideo
import com.mylibrary.video.data.VideoAppSettings

@Composable
fun SettingsScreen(
    settings: VideoAppSettings,
    ui: VideoUiState,
    onSaveSettings: ((VideoAppSettings) -> VideoAppSettings) -> Unit,
    onTestAndRefresh: () -> Unit,
    onCheckUpdates: () -> Unit,
    onInstallUpdate: (Context) -> Unit,
    onRestoreHiddenVideo: (HiddenPhoneVideo) -> Unit,
    onRestoreAllHiddenVideos: () -> Unit,
) {
    val context = LocalContext.current
    var lanUrl by remember(settings.myLibraryLanUrl) { mutableStateOf(settings.myLibraryLanUrl) }
    var extUrl by remember(settings.myLibraryExternalUrl) { mutableStateOf(settings.myLibraryExternalUrl) }
    var davLan by remember(settings.webDavLanUrl) { mutableStateOf(settings.webDavLanUrl) }
    var davExt by remember(settings.webDavExternalUrl) { mutableStateOf(settings.webDavExternalUrl) }
    var davSub by remember(settings.webDavSubpath) { mutableStateOf(settings.webDavSubpath) }
    var davUser by remember(settings.webDavUsername) { mutableStateOf(settings.webDavUsername) }
    var davPass by remember(settings.webDavPassword) { mutableStateOf(settings.webDavPassword) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Slate950)
            .verticalScroll(rememberScrollState())
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("MyLibrary Video Settings", color = Color.White, fontWeight = FontWeight.ExtraBold, fontSize = 18.sp)

        // OTA App Updates Card
        Card(colors = CardDefaults.cardColors(containerColor = Slate900), shape = RoundedCornerShape(12.dp)) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    "App Version v${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})",
                    color = Sky300,
                    fontWeight = FontWeight.Bold,
                    fontSize = 14.sp,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Automatically check for updates on startup", color = Color.White, fontSize = 13.sp, modifier = Modifier.weight(1f))
                    Switch(
                        checked = settings.autoCheckUpdates,
                        onCheckedChange = { v -> onSaveSettings { it.copy(autoCheckUpdates = v) } },
                    )
                }
                if (ui.updateStatusText.isNotBlank()) {
                    Text(ui.updateStatusText, color = Color.White, fontSize = 12.sp)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = onCheckUpdates) {
                        Text("Check for Updates")
                    }
                    if (ui.updateInfo?.isNewerThanInstalled == true) {
                        Button(
                            onClick = { onInstallUpdate(context) },
                            enabled = !ui.isDownloadingUpdate,
                            colors = ButtonDefaults.buttonColors(containerColor = Emerald400),
                        ) {
                            Text("Install v${ui.updateInfo.versionName}", color = Slate950, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }

        // Companion Apps & Installation Instructions Card
        Card(colors = CardDefaults.cardColors(containerColor = Slate900), shape = RoundedCornerShape(12.dp)) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Companion Apps & Install Instructions", color = Emerald400, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                Text(
                    "1. Both MyLibrary Video and MyLibrary Audio install side-by-side on Android with separate icons & settings.\n" +
                        "2. First-time install: tap Download below (or open ${settings.myLibraryLanUrl}/ in Chrome -> 'Install Apps'). If prompted 'not allowed to install unknown apps', tap Settings -> toggle ON 'Allow from this source' -> Install.\n" +
                        "3. Future updates: tap 'Check for Updates' above for 1-tap OTA upgrades without opening a browser.\n" +
                        "4. Ebooks in Moon+ Reader: Net Library -> Add catalog -> ${settings.myLibraryLanUrl}/opds",
                    color = Color(0xFFCBD5E1),
                    fontSize = 12.sp,
                )
                OutlinedButton(
                    onClick = {
                        val base = settings.myLibraryLanUrl.trimEnd('/')
                        runCatching {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW, Uri.parse("$base/api/audiobook/?app_apk=1"))
                                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            )
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Download & Install MyLibrary Audio (APK)", color = Sky300, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                }
            }
        }

        // MyLibrary Server & WebDAV Sync Card
        Card(colors = CardDefaults.cardColors(containerColor = Slate900), shape = RoundedCornerShape(12.dp)) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("MyLibrary Server & WebDAV Bookmark Sync", color = Sky300, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                OutlinedTextField(
                    value = lanUrl,
                    onValueChange = { lanUrl = it },
                    label = { Text("MyLibrary LAN URL") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = extUrl,
                    onValueChange = { extUrl = it },
                    label = { Text("MyLibrary External / VPN URL (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Enable WebDAV Off-LAN Bookmark Fallback", color = Color.White, fontSize = 13.sp)
                    Switch(
                        checked = settings.webDavEnabled,
                        onCheckedChange = { v -> onSaveSettings { it.copy(webDavEnabled = v) } },
                    )
                }
                OutlinedTextField(
                    value = davLan,
                    onValueChange = { davLan = it },
                    label = { Text("WebDAV LAN URL") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = davExt,
                    onValueChange = { davExt = it },
                    label = { Text("WebDAV External URL") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = davSub,
                    onValueChange = { davSub = it },
                    label = { Text("WebDAV Folder Subpath") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = davUser,
                        onValueChange = { davUser = it },
                        label = { Text("WebDAV User") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = davPass,
                        onValueChange = { davPass = it },
                        label = { Text("WebDAV Password") },
                        singleLine = true,
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.weight(1f),
                    )
                }
                Button(
                    onClick = {
                        onSaveSettings {
                            it.copy(
                                myLibraryLanUrl = lanUrl,
                                myLibraryExternalUrl = extUrl,
                                webDavLanUrl = davLan,
                                webDavExternalUrl = davExt,
                                webDavSubpath = davSub,
                                webDavUsername = davUser,
                                webDavPassword = davPass,
                            )
                        }
                        onTestAndRefresh()
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = Sky400),
                ) {
                    Text("Save & Sync Now", color = Slate950, fontWeight = FontWeight.Bold)
                }
            }
        }

        // Playback Preferences Card
        Card(colors = CardDefaults.cardColors(containerColor = Slate900), shape = RoundedCornerShape(12.dp)) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Playback & Sync Preferences", color = Sky300, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Auto-advance when actively watching a lesson", color = Color.White, fontSize = 13.sp, modifier = Modifier.weight(1f))
                    Switch(
                        checked = settings.autoAdvanceNextLesson,
                        onCheckedChange = { v -> onSaveSettings { it.copy(autoAdvanceNextLesson = v) } },
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Auto-sync offline bookmarks on Wi-Fi reconnect", color = Color.White, fontSize = 13.sp, modifier = Modifier.weight(1f))
                    Switch(
                        checked = settings.autoSyncOnReconnect,
                        onCheckedChange = { v -> onSaveSettings { it.copy(autoSyncOnReconnect = v) } },
                    )
                }
            }
        }

        // Hidden on This Phone Restore Card
        if (settings.hiddenVideos.isNotEmpty()) {
            Card(colors = CardDefaults.cardColors(containerColor = Slate900), shape = RoundedCornerShape(12.dp)) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("Removed from This Phone (${settings.hiddenVideos.size})", color = Amber400, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                        TextButton(onClick = onRestoreAllHiddenVideos) {
                            Text("Restore All", color = Sky400)
                        }
                    }
                    settings.hiddenVideos.forEach { hv ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(hv.title, color = Color.White, fontSize = 12.sp, modifier = Modifier.weight(1f))
                            TextButton(onClick = { onRestoreHiddenVideo(hv) }) {
                                Text("Restore", color = Emerald400, fontSize = 12.sp)
                            }
                        }
                    }
                }
            }
        }
    }
}
