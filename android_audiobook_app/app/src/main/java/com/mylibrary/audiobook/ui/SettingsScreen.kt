package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.AppSettings

@Composable
fun SettingsScreen(
    settings: AppSettings,
    webDavTestResult: String?,
    lastSyncStatus: String,
    updateStatusText: String,
    storageBytes: Long,
    onSaveSettings: (AppSettings) -> Unit,
    onTestWebDav: () -> Unit,
    onSyncAllBookmarks: () -> Unit,
    onCheckForUpdates: () -> Unit,
) {
    var lanServer by remember(settings.myLibraryLanUrl) { mutableStateOf(settings.myLibraryLanUrl) }
    var extServer by remember(settings.myLibraryExternalUrl) { mutableStateOf(settings.myLibraryExternalUrl) }
    var webDavEnabled by remember(settings.webDavEnabled) { mutableStateOf(settings.webDavEnabled) }
    var autoSync by remember(settings.autoSyncWebDav) { mutableStateOf(settings.autoSyncWebDav) }
    var davLan by remember(settings.webDavLanUrl) { mutableStateOf(settings.webDavLanUrl) }
    var davExt by remember(settings.webDavExternalUrl) { mutableStateOf(settings.webDavExternalUrl) }
    var davSub by remember(settings.webDavSubpath) { mutableStateOf(settings.webDavSubpath) }
    var davUser by remember(settings.webDavUsername) { mutableStateOf(settings.webDavUsername) }
    var davPass by remember(settings.webDavPassword) { mutableStateOf(settings.webDavPassword) }
    var shakeEnabled by remember(settings.shakeToExtendSleep) { mutableStateOf(settings.shakeToExtendSleep) }
    var shakeMins by remember(settings.shakeExtendMinutes) { mutableIntStateOf(settings.shakeExtendMinutes) }
    var smartAutoRewind by remember(settings.smartAutoRewind) { mutableStateOf(settings.smartAutoRewind) }
    var autoBookmarkBeforeJump by remember(settings.autoBookmarkBeforeJump) { mutableStateOf(settings.autoBookmarkBeforeJump) }
    var volumeBoostDb by remember(settings.volumeBoostDb) { mutableIntStateOf(settings.volumeBoostDb) }
    var skipSilence by remember(settings.skipSilence) { mutableStateOf(settings.skipSilence) }
    var btSkipSeeks by remember(settings.bluetoothSkipSeeksInsteadOfChapter) { mutableStateOf(settings.bluetoothSkipSeeksInsteadOfChapter) }
    var autoSyncReconnect by remember(settings.autoSyncOnReconnect) { mutableStateOf(settings.autoSyncOnReconnect) }
    var autoUpdate by remember(settings.autoCheckUpdates) { mutableStateOf(settings.autoCheckUpdates) }
    var showPassword by remember { mutableStateOf(false) }

    fun persistNow() {
        onSaveSettings(
            settings.copy(
                myLibraryLanUrl = lanServer,
                myLibraryExternalUrl = extServer,
                webDavEnabled = webDavEnabled,
                autoSyncWebDav = autoSync,
                webDavLanUrl = davLan,
                webDavExternalUrl = davExt,
                webDavSubpath = davSub,
                webDavUsername = davUser,
                webDavPassword = davPass,
                shakeToExtendSleep = shakeEnabled,
                shakeExtendMinutes = shakeMins,
                smartAutoRewind = smartAutoRewind,
                autoBookmarkBeforeJump = autoBookmarkBeforeJump,
                volumeBoostDb = volumeBoostDb,
                skipSilence = skipSilence,
                bluetoothSkipSeeksInsteadOfChapter = btSkipSeeks,
                autoSyncOnReconnect = autoSyncReconnect,
                autoCheckUpdates = autoUpdate,
            )
        )
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MyLibColors.BgDeep)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 12.dp, bottom = 110.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Settings & WebDAV Sync", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, color = MyLibColors.TextPrimary)

        // Section 1: MyLibrary Server
        SectionCard(title = "MyLibrary NAS Server") {
            OutlinedTextField(
                value = lanServer,
                onValueChange = { lanServer = it },
                label = { Text("LAN Server URL") },
                placeholder = { Text("http://192.168.1.43:8080/mylibrary") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = extServer,
                onValueChange = { extServer = it },
                label = { Text("External Server URL (optional)") },
                placeholder = { Text("http://217.180.204.68:8080/mylibrary") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
        }

        // Section 2: WebDAV Bookmarks (U:\webdav\Apps\Audiobooks)
        SectionCard(title = "WebDAV Bookmarks (U:\\webdav\\Apps\\Audiobooks)") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text("Enable WebDAV Bookmark Sync", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                Switch(checked = webDavEnabled, onCheckedChange = { webDavEnabled = it })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text("Auto-sync on pause / sleep / bookmark", color = MyLibColors.TextSecondary, fontSize = 13.sp)
                Switch(checked = autoSync, onCheckedChange = { autoSync = it })
            }
            OutlinedTextField(
                value = davLan,
                onValueChange = { davLan = it },
                label = { Text("WebDAV LAN Base URL") },
                placeholder = { Text("http://192.168.1.43:5005/common/webdav") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = davExt,
                onValueChange = { davExt = it },
                label = { Text("WebDAV External Base URL") },
                placeholder = { Text("http://217.180.204.68:2005/common/webdav") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = davSub,
                onValueChange = { davSub = it },
                label = { Text("Bookmark Subfolder Path") },
                placeholder = { Text("Apps/Audiobooks") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = davUser,
                onValueChange = { davUser = it },
                label = { Text("WebDAV Username") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = davPass,
                onValueChange = { davPass = it },
                label = { Text("WebDAV Password") },
                singleLine = true,
                visualTransformation = if (showPassword) VisualTransformation.None else PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                trailingIcon = {
                    IconButton(onClick = { showPassword = !showPassword }) {
                        Icon(
                            if (showPassword) Icons.Rounded.VisibilityOff else Icons.Rounded.Visibility,
                            contentDescription = "Toggle password",
                        )
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = { persistNow(); onTestWebDav() },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(Icons.Rounded.WifiFind, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Save & Test", fontWeight = FontWeight.Bold)
                }
                OutlinedButton(
                    onClick = { persistNow(); onSyncAllBookmarks() },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Sync All Now", color = MyLibColors.Emerald, fontWeight = FontWeight.Bold)
                }
            }

            if (!webDavTestResult.isNullOrBlank()) {
                Text(
                    text = webDavTestResult,
                    color = if (webDavTestResult.startsWith("✓")) MyLibColors.Emerald else MyLibColors.Rose,
                    fontSize = 12.sp,
                )
            }
            Text(
                text = "Status: $lastSyncStatus",
                color = MyLibColors.TextMuted,
                fontSize = 11.sp,
            )
        }

        // Section 3: Playback, Audio & Driving
        SectionCard(title = "Playback, Audio & Driving") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Smart auto-rewind on resume", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Rewinds -5s / -15s / -30s based on pause duration", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = smartAutoRewind, onCheckedChange = { smartAutoRewind = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Auto-bookmark before big jumps", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Saves your previous spot into the 10-bookmark list + Undo", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = autoBookmarkBeforeJump, onCheckedChange = { autoBookmarkBeforeJump = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Bluetooth / Car Next & Prev = ±30s/15s", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Prevents steering-wheel or earbud clicks from skipping chapters", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = btSkipSeeks, onCheckedChange = { btSkipSeeks = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Auto-sync bookmarks when back online", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Flushes offline listening progress when Wi-Fi/data reconnects", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = autoSyncReconnect, onCheckedChange = { autoSyncReconnect = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Skip Silence", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Trims long pauses without altering voice pitch", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = skipSilence, onCheckedChange = { skipSilence = it; persistNow() })
            }
            Text("Default Volume Boost", color = MyLibColors.TextSecondary, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                listOf(0, 3, 6, 9, 12).forEach { db ->
                    FilterChip(
                        selected = volumeBoostDb == db,
                        onClick = { volumeBoostDb = db; persistNow() },
                        label = { Text(if (db == 0) "Off" else "+${db}dB", fontSize = 11.sp) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }

        // Section 4: Sleep Timer & Shake-to-Extend
        SectionCard(title = "Sleep Timer & Gestures") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Shake phone to extend sleep timer", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Gently shake during countdown or within 45s of pause", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = shakeEnabled, onCheckedChange = { shakeEnabled = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                listOf(5, 10, 15, 20, 30).forEach { m ->
                    FilterChip(
                        selected = shakeMins == m,
                        onClick = { shakeMins = m; persistNow() },
                        label = { Text("+${m}m", fontSize = 12.sp) },
                    )
                }
            }
        }

        // Section 4: Over-the-Air App Updates
        SectionCard(title = "App Updates (LAN / WebDAV)") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Check for updates on startup", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text(updateStatusText, color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = autoUpdate, onCheckedChange = { autoUpdate = it; persistNow() })
            }
            OutlinedButton(
                onClick = { persistNow(); onCheckForUpdates() },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            ) {
                Icon(Icons.Rounded.SystemUpdate, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text("Check for Updates Now", color = MyLibColors.SkyLight, fontWeight = FontWeight.Bold)
            }
        }

        // Section 5: Save button & Storage summary
        Button(
            onClick = { persistNow() },
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(12.dp),
        ) {
            Icon(Icons.Rounded.Save, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("Save Settings", fontWeight = FontWeight.Bold)
        }

        Text(
            text = "App offline audiobook storage used: ${formatBytes(storageBytes)}",
            color = MyLibColors.TextMuted,
            fontSize = 12.sp,
        )
    }
}

@Composable
private fun SectionCard(
    title: String,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        color = MyLibColors.BgSurface,
        shape = RoundedCornerShape(14.dp),
        border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(title, color = MyLibColors.SkyAccent, fontWeight = FontWeight.Bold, fontSize = 14.sp)
            content()
        }
    }
}
