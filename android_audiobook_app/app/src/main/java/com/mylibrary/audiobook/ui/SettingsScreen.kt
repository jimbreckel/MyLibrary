package com.mylibrary.audiobook.ui

import android.content.Intent
import android.net.Uri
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.AppSettings
import com.mylibrary.audiobook.data.HiddenPhoneBook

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
    onRestoreHiddenBook: (HiddenPhoneBook) -> Unit = {},
    onRestoreAllHiddenBooks: () -> Unit = {},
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
    var chapterPauseSecs by remember(settings.chapterPauseSeconds) { mutableIntStateOf(settings.chapterPauseSeconds) }
    var volumeBoostDb by remember(settings.volumeBoostDb) { mutableIntStateOf(settings.volumeBoostDb) }
    var skipSilence by remember(settings.skipSilence) { mutableStateOf(settings.skipSilence) }
    var btSkipSeeks by remember(settings.bluetoothSkipSeeksInsteadOfChapter) { mutableStateOf(settings.bluetoothSkipSeeksInsteadOfChapter) }
    var autoSyncReconnect by remember(settings.autoSyncOnReconnect) { mutableStateOf(settings.autoSyncOnReconnect) }
    var autoUpdate by remember(settings.autoCheckUpdates) { mutableStateOf(settings.autoCheckUpdates) }
    var autoUpdatePartialRtm by remember(settings.autoUpdatePartialRtmOnWifi) { mutableStateOf(settings.autoUpdatePartialRtmOnWifi) }
    var autoDownloadCompletedRtm by remember(settings.autoDownloadCompletedRtmOnWifi) { mutableStateOf(settings.autoDownloadCompletedRtmOnWifi) }
    var autoPruneDays by remember(settings.autoPruneFinishedDownloadsDays) { mutableIntStateOf(settings.autoPruneFinishedDownloadsDays) }
    var moonAutoSyncMode by remember(settings.moonAutoSyncMode) { mutableStateOf(settings.moonAutoSyncMode) }
    var featureShelvesTab by remember(settings.featureShelvesTab) { mutableStateOf(settings.featureShelvesTab) }
    var featureReadToMe by remember(settings.featureReadToMe) { mutableStateOf(settings.featureReadToMe) }
    var featureMoonSync by remember(settings.featureMoonSync) { mutableStateOf(settings.featureMoonSync) }
    var featureOfflineChapterBadges by remember(settings.featureOfflineChapterBadges) { mutableStateOf(settings.featureOfflineChapterBadges) }
    var featureCarBedsideMode by remember(settings.featureCarBedsideMode) { mutableStateOf(settings.featureCarBedsideMode) }
    var featureSceneIllustrations by remember(settings.featureSceneIllustrations) { mutableStateOf(settings.featureSceneIllustrations) }
    var showPassword by remember { mutableStateOf(false) }
    val context = LocalContext.current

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
                chapterPauseSeconds = chapterPauseSecs,
                volumeBoostDb = volumeBoostDb,
                skipSilence = skipSilence,
                bluetoothSkipSeeksInsteadOfChapter = btSkipSeeks,
                autoSyncOnReconnect = autoSyncReconnect,
                autoCheckUpdates = autoUpdate,
                autoUpdatePartialRtmOnWifi = autoUpdatePartialRtm,
                autoDownloadCompletedRtmOnWifi = autoDownloadCompletedRtm,
                autoPruneFinishedDownloadsDays = autoPruneDays,
                moonAutoSyncMode = moonAutoSyncMode,
                featureShelvesTab = featureShelvesTab,
                featureReadToMe = featureReadToMe,
                featureMoonSync = featureMoonSync,
                featureOfflineChapterBadges = featureOfflineChapterBadges,
                featureCarBedsideMode = featureCarBedsideMode,
                featureSceneIllustrations = featureSceneIllustrations,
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

        // Section 0: Feature Enable / Disable Switches
        SectionCard(title = "Features (Enable / Disable)") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Shelves Browser Tab", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Show Shelves tab (Tags, Authors, Publishers, Smart Shelves)", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureShelvesTab, onCheckedChange = { featureShelvesTab = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Read-to-Me Tab & Progress Bar", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Show Read-to-Me Queue tab, live hint bar & queue polling", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureReadToMe, onCheckedChange = { featureReadToMe = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Moon+ Reader Ebook Sync", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Show Moon+ sync buttons, \"Moon+ is Ahead\" banner & Wi-Fi checks", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureMoonSync, onCheckedChange = { featureMoonSync = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Per-Chapter Offline Badges", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Show ✓ X/X Offline and X/Y Offline • Update pills on downloads", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureOfflineChapterBadges, onCheckedChange = { featureOfflineChapterBadges = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Car / Bedside Mode", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Show big-button Car / Bedside mode toggle in Now Playing", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureCarBedsideMode, onCheckedChange = { featureCarBedsideMode = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("AI Scene Art in Player", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text("Cross-fade cover art to synchronized scene illustrations while listening", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
                Switch(checked = featureSceneIllustrations, onCheckedChange = { featureSceneIllustrations = it; persistNow() })
            }
        }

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
                    Text("Pause between chapters", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text(
                        if (chapterPauseSecs > 0) "Pauses ${chapterPauseSecs}s before starting the next chapter"
                        else "Off (immediate chapter transitions)",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(
                    checked = chapterPauseSecs > 0,
                    onCheckedChange = { on ->
                        chapterPauseSecs = if (on) 5 else 0
                        persistNow()
                    },
                )
            }
            if (chapterPauseSecs > 0) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf(3, 5, 8, 10, 15).forEach { sec ->
                        FilterChip(
                            selected = chapterPauseSecs == sec,
                            onClick = { chapterPauseSecs = sec; persistNow() },
                            label = { Text("${sec}s", fontSize = 11.sp) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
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
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Volume Boost", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text(
                        if (volumeBoostDb > 0) "Enabled (+${volumeBoostDb}dB loudness gain)" else "Disabled (standard playback level)",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(
                    checked = volumeBoostDb > 0,
                    onCheckedChange = { on ->
                        volumeBoostDb = if (on) 6 else 0
                        persistNow()
                    },
                )
            }
            if (volumeBoostDb > 0) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf(3, 6, 9, 12).forEach { db ->
                        FilterChip(
                            selected = volumeBoostDb == db,
                            onClick = { volumeBoostDb = db; persistNow() },
                            label = { Text("+${db}dB", fontSize = 11.sp) },
                            modifier = Modifier.weight(1f),
                        )
                    }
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

        // Section 4: Offline & Sync Automation
        SectionCard(title = "Offline & Sync Automation") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Auto-update partial Read-to-Me downloads", color = if (featureReadToMe) MyLibColors.TextPrimary else MyLibColors.TextMuted, fontSize = 14.sp)
                    Text(
                        if (featureReadToMe) "Pulls newly built chapters when back on home Wi-Fi" else "Disabled in Features above",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(enabled = featureReadToMe, checked = autoUpdatePartialRtm, onCheckedChange = { autoUpdatePartialRtm = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Auto-download completed Read-to-Me books", color = if (featureReadToMe) MyLibColors.TextPrimary else MyLibColors.TextMuted, fontSize = 14.sp)
                    Text(
                        if (featureReadToMe) "Saves newly finished Read-to-Me audiobooks on home Wi-Fi" else "Disabled in Features above",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(enabled = featureReadToMe, checked = autoDownloadCompletedRtm, onCheckedChange = { autoDownloadCompletedRtm = it; persistNow() })
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Auto-delete finished downloads", color = MyLibColors.TextPrimary, fontSize = 14.sp)
                    Text(
                        if (autoPruneDays > 0) "Removes finished books older than ${autoPruneDays}d" else "Disabled (keep all downloads)",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(
                    checked = autoPruneDays > 0,
                    onCheckedChange = { on ->
                        autoPruneDays = if (on) 14 else 0
                        persistNow()
                    },
                )
            }
            if (autoPruneDays > 0) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf(7 to "7d", 14 to "14d", 30 to "30d").forEach { (d, lbl) ->
                        FilterChip(
                            selected = autoPruneDays == d,
                            onClick = { autoPruneDays = d; persistNow() },
                            label = { Text(lbl, fontSize = 11.sp) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
            Text("Moon+ Reader Wi-Fi Auto-Sync", color = if (featureMoonSync) MyLibColors.TextSecondary else MyLibColors.TextMuted, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
            if (featureMoonSync) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf("off" to "Off", "notify" to "Notify", "auto_furthest" to "Auto-Apply").forEach { (m, lbl) ->
                        FilterChip(
                            selected = moonAutoSyncMode == m,
                            onClick = { moonAutoSyncMode = m; persistNow() },
                            label = { Text(lbl, fontSize = 11.sp) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            } else {
                Text("Disabled in Features above", color = MyLibColors.TextMuted, fontSize = 11.sp)
            }
        }

        // Section 4.5: Books Removed / Hidden on This Phone (Server Untouched)
        SectionCard(title = "Removed from This Phone (${settings.hiddenBooks.size})") {
            if (settings.hiddenBooks.isEmpty()) {
                Text(
                    text = "No books are hidden on this phone. Removing a book from Library, Downloads, or Now Playing hides it locally here without affecting your MyLibrary server.",
                    color = MyLibColors.TextMuted,
                    fontSize = 12.sp,
                )
            } else {
                Text(
                    text = "These books were removed from this phone app only (still safe on your MyLibrary server). Tap Restore to bring any book back.",
                    color = MyLibColors.TextMuted,
                    fontSize = 12.sp,
                )
                settings.hiddenBooks.forEach { hb ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f).padding(end = 8.dp)) {
                            Text(hb.title, color = MyLibColors.TextPrimary, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
                            if (hb.authors.isNotBlank()) {
                                Text(hb.authors, color = MyLibColors.TextMuted, fontSize = 11.sp, maxLines = 1)
                            }
                        }
                        OutlinedButton(
                            onClick = { onRestoreHiddenBook(hb) },
                            shape = RoundedCornerShape(8.dp),
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        ) {
                            Text("Restore", color = MyLibColors.Emerald, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                if (settings.hiddenBooks.size > 1) {
                    OutlinedButton(
                        onClick = onRestoreAllHiddenBooks,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    ) {
                        Icon(Icons.Rounded.Restore, contentDescription = null, tint = MyLibColors.SkyLight, modifier = Modifier.size(17.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Restore All (${settings.hiddenBooks.size})", color = MyLibColors.SkyLight, fontWeight = FontWeight.Bold)
                    }
                }
            }
        }

        // Section 5: Over-the-Air App Updates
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

        // Section 5b: Companion Apps & Installation Instructions
        SectionCard(title = "Companion Apps & Install Instructions") {
            Text(
                text = "1. MyLibrary Audio and MyLibrary Video install side-by-side on Android with separate icons & settings.\n" +
                    "2. First-time install: tap below to download MyLibrary Video (or open ${lanServer.trimEnd('/')}/ in Chrome -> 'Install Apps'). If Android prompts 'not allowed to install unknown apps', tap Settings -> toggle ON 'Allow from this source' -> Install.\n" +
                    "3. Future updates: tap 'Check for Updates Now' above for 1-tap OTA upgrades.\n" +
                    "4. Moon+ Reader Ebooks & Illustrated EPUBs: Net Library -> Add catalog -> ${lanServer.trimEnd('/')}/opds",
                color = MyLibColors.TextMuted,
                fontSize = 12.sp,
                lineHeight = 17.sp,
            )
            OutlinedButton(
                onClick = {
                    val base = lanServer.trimEnd('/')
                    runCatching {
                        context.startActivity(
                            Intent(Intent.ACTION_VIEW, Uri.parse("$base/api/video/?app_apk=1"))
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        )
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            ) {
                Icon(Icons.Rounded.OndemandVideo, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text("Download & Install MyLibrary Video (APK)", color = MyLibColors.Emerald, fontWeight = FontWeight.Bold)
            }
            OutlinedButton(
                onClick = {
                    val base = lanServer.trimEnd('/')
                    runCatching {
                        context.startActivity(
                            Intent(Intent.ACTION_VIEW, Uri.parse("$base/api/music/?app_apk=1"))
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        )
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            ) {
                Icon(Icons.Rounded.MusicNote, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text("Download & Install MyLibrary Music (APK)", color = MyLibColors.PurpleSoft, fontWeight = FontWeight.Bold)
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
