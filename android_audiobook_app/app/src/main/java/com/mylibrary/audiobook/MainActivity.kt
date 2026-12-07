package com.mylibrary.audiobook

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.DownloadDone
import androidx.compose.material.icons.rounded.Headphones
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.mylibrary.audiobook.data.CompanionPdf
import com.mylibrary.audiobook.ui.*

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MyLibraryAudioTheme {
                MyLibraryAudioRoot()
            }
        }
    }
}

@Composable
private fun MyLibraryAudioRoot(vm: MainViewModel = viewModel()) {
    val context = LocalContext.current
    var selectedTab by remember { mutableIntStateOf(0) }
    var showFullPlayer by remember { mutableStateOf(false) }

    val settings by vm.settings.collectAsState()
    val playerState by vm.playerState.collectAsState()
    val libraryBooks by vm.libraryBooks.collectAsState()
    val libraryTotal by vm.libraryTotal.collectAsState()
    val libraryLoading by vm.libraryLoading.collectAsState()
    val libraryError by vm.libraryError.collectAsState()
    val downloadedBooks by vm.downloadedBooks.collectAsState()
    val localFolderBooks by vm.localFolderBooks.collectAsState()
    val downloadsLoading by vm.downloadsLoading.collectAsState()
    val searchQuery by vm.searchQuery.collectAsState()
    val sortMode by vm.sortMode.collectAsState()
    val openingBookId by vm.openingBookId.collectAsState()
    val activeDownloads by vm.activeDownloads.collectAsState()
    val lastSyncStatus by vm.lastSyncStatus.collectAsState()
    val toastMessage by vm.toastMessage.collectAsState()
    val webDavTestResult by vm.webDavTestResult.collectAsState()
    val storageBytes by vm.storageBytes.collectAsState()
    val availableUpdate by vm.availableUpdate.collectAsState()
    val updateStatusText by vm.updateStatusText.collectAsState()
    val updateDownloadProgress by vm.updateDownloadProgress.collectAsState()

    val snackbarHostState = remember { SnackbarHostState() }

    LaunchedEffect(toastMessage) {
        if (!toastMessage.isNullOrBlank()) {
            snackbarHostState.showSnackbar(toastMessage!!)
            vm.clearToast()
        }
    }

    // Request notification + media audio permission on first launch for smooth background playback & local Downloads access
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { vm.refreshDownloads() }

    LaunchedEffect(Unit) {
        val perms = buildList {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                add(Manifest.permission.POST_NOTIFICATIONS)
                add(Manifest.permission.READ_MEDIA_AUDIO)
            } else {
                add(Manifest.permission.READ_EXTERNAL_STORAGE)
            }
        }
        permLauncher.launch(perms.toTypedArray())
    }

    // SAF directory picker for local Android Downloads / Audiobooks folders
    val folderPicker = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocumentTree()
    ) { treeUri: Uri? ->
        if (treeUri != null) {
            runCatching {
                context.contentResolver.takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
            }
            vm.addLocalDownloadsFolder(treeUri)
        }
    }

    val openCompanionPdf: (CompanionPdf) -> Unit = { pdf ->
        runCatching {
            val intent = Intent(Intent.ACTION_VIEW, Uri.parse(pdf.urlOrUri)).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            context.startActivity(intent)
        }
    }

    if (showFullPlayer && playerState.currentBook != null) {
        NowPlayingScreen(
            playerState = playerState,
            controller = vm.playerController,
            shakeEnabled = settings.shakeToExtendSleep,
            shakeExtendMinutes = settings.shakeExtendMinutes,
            webDavStatus = lastSyncStatus,
            onToggleShake = { enabled ->
                vm.settingsStore.update { it.copy(shakeToExtendSleep = enabled) }
                vm.playerController.refreshShakeListenerState()
            },
            onCollapse = { showFullPlayer = false },
            onSyncBookmarksNow = { vm.syncAllBookmarksNow() },
            onOpenPdf = openCompanionPdf,
        )
        return
    }

    Scaffold(
        containerColor = MyLibColors.BgDeep,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            Column {
                if (playerState.currentBook != null) {
                    MiniPlayerBar(
                        playerState = playerState,
                        onExpand = { showFullPlayer = true },
                        onTogglePlay = { vm.playerController.togglePlayPause() },
                        onRewind15 = { vm.playerController.seekRelative(-15) },
                        onForward30 = { vm.playerController.seekRelative(30) },
                    )
                }
                NavigationBar(containerColor = MyLibColors.BgSurface) {
                    NavigationBarItem(
                        selected = selectedTab == 0,
                        onClick = { selectedTab = 0 },
                        icon = { Icon(Icons.Rounded.Headphones, contentDescription = "Library") },
                        label = { Text("Library") },
                    )
                    NavigationBarItem(
                        selected = selectedTab == 1,
                        onClick = { selectedTab = 1; vm.refreshDownloads() },
                        icon = { Icon(Icons.Rounded.DownloadDone, contentDescription = "Downloads") },
                        label = { Text("Downloads") },
                    )
                    NavigationBarItem(
                        selected = selectedTab == 2,
                        onClick = { selectedTab = 2 },
                        icon = { Icon(Icons.Rounded.Settings, contentDescription = "Settings") },
                        label = { Text("Settings") },
                    )
                }
            }
        }
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            when (selectedTab) {
                0 -> LibraryScreen(
                    books = libraryBooks,
                    totalCount = libraryTotal,
                    isLoading = libraryLoading,
                    error = libraryError,
                    searchQuery = searchQuery,
                    sortMode = sortMode,
                    openingBookId = openingBookId,
                    activeDownloads = activeDownloads,
                    onSearchChange = { vm.updateSearchQuery(it) },
                    onSearchSubmit = { vm.refreshLibrary() },
                    onSortChange = { vm.updateSortMode(it) },
                    onRefresh = { vm.refreshLibrary() },
                    onSyncWebDav = { vm.syncAllBookmarksNow() },
                    onPlayBook = { book -> vm.playBook(book) { showFullPlayer = true } },
                    onDownloadBook = { vm.downloadBook(it) },
                    onCancelDownload = { vm.cancelDownload(it) },
                )

                1 -> DownloadsScreen(
                    appDownloadedBooks = downloadedBooks,
                    localFolderBooks = localFolderBooks,
                    localFolderUris = settings.localFolderUris,
                    isLoading = downloadsLoading,
                    storageBytes = storageBytes,
                    onPickLocalFolder = { folderPicker.launch(null) },
                    onRemoveLocalFolder = { vm.removeLocalDownloadsFolder(it) },
                    onRescan = { vm.refreshDownloads() },
                    onSyncWebDav = { vm.syncAllBookmarksNow() },
                    onPlayBook = { book -> vm.playBook(book) { showFullPlayer = true } },
                    onDeleteAppDownload = { vm.deleteDownload(it) },
                )

                2 -> SettingsScreen(
                    settings = settings,
                    webDavTestResult = webDavTestResult,
                    lastSyncStatus = lastSyncStatus,
                    updateStatusText = updateStatusText,
                    storageBytes = storageBytes,
                    onSaveSettings = { next ->
                        vm.settingsStore.update { next }
                        vm.playerController.refreshShakeListenerState()
                        vm.refreshLibrary()
                    },
                    onTestWebDav = { vm.testWebDavConnection() },
                    onSyncAllBookmarks = { vm.syncAllBookmarksNow() },
                    onCheckForUpdates = { vm.checkForUpdates(manual = true) },
                )
            }
        }
    }

    // Automatic In-App OTA Update Prompt
    val upd = availableUpdate
    if (upd != null) {
        AlertDialog(
            onDismissRequest = { vm.dismissUpdateDialog() },
            containerColor = MyLibColors.BgSurface,
            titleContentColor = MyLibColors.TextPrimary,
            textContentColor = MyLibColors.TextSecondary,
            title = { Text("Update Available: v${upd.versionName}") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = if (upd.notes.isNotBlank()) upd.notes
                        else "A newer build (v${upd.versionName}, build ${upd.versionCode}) is available on your NAS.",
                    )
                    if (upd.sizeBytes > 0L) {
                        Text(
                            text = "Size: ${formatBytes(upd.sizeBytes)}${if (upd.builtAt.isNotBlank()) " • Built ${upd.builtAt}" else ""}",
                            color = MyLibColors.TextMuted,
                        )
                    }
                    val prog = updateDownloadProgress
                    if (prog != null) {
                        LinearProgressIndicator(
                            progress = { prog },
                            modifier = Modifier.fillMaxWidth(),
                            color = MyLibColors.SkyAccent,
                        )
                        Text("Downloading APK... ${(prog * 100).toInt()}%", color = MyLibColors.SkyLight)
                    }
                }
            },
            confirmButton = {
                Button(
                    enabled = updateDownloadProgress == null,
                    onClick = { vm.downloadAndInstallUpdate(context) },
                ) {
                    Text(if (updateDownloadProgress != null) "Downloading..." else "Download & Install")
                }
            },
            dismissButton = {
                if (updateDownloadProgress == null) {
                    TextButton(onClick = { vm.dismissUpdateDialog() }) {
                        Text("Later")
                    }
                }
            },
        )
    }
}
