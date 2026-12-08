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
import androidx.compose.material.icons.rounded.CollectionsBookmark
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
    private val openPlayerTrigger = mutableIntStateOf(0)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (intent?.getBooleanExtra(EXTRA_OPEN_NOW_PLAYING, false) == true) {
            openPlayerTrigger.intValue += 1
        }
        setContent {
            MyLibraryAudioTheme {
                MyLibraryAudioRoot(openPlayerSignal = openPlayerTrigger.intValue)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra(EXTRA_OPEN_NOW_PLAYING, false)) {
            openPlayerTrigger.intValue += 1
        }
    }

    companion object {
        const val EXTRA_OPEN_NOW_PLAYING = "open_now_playing"
    }
}

@Composable
private fun MyLibraryAudioRoot(
    openPlayerSignal: Int = 0,
    vm: MainViewModel = viewModel(),
) {
    val context = LocalContext.current
    var selectedTab by remember { mutableIntStateOf(0) }
    var showFullPlayer by remember { mutableStateOf(false) }

    val settings by vm.settings.collectAsState()
    val playerState by vm.playerState.collectAsState()
    val libraryBooks by vm.libraryBooks.collectAsState()
    val libraryTotal by vm.libraryTotal.collectAsState()
    val libraryLoading by vm.libraryLoading.collectAsState()
    val libraryLoadingMore by vm.libraryLoadingMore.collectAsState()
    val hasMoreLibrary by vm.hasMoreLibrary.collectAsState()
    val libraryFilter by vm.libraryFilter.collectAsState()
    val shelvesSummary by vm.shelvesSummary.collectAsState()
    val shelvesLoading by vm.shelvesLoading.collectAsState()
    val selectedTagShelf by vm.selectedTagShelf.collectAsState()
    val selectedAuthorShelf by vm.selectedAuthorShelf.collectAsState()
    val selectedPublisherShelf by vm.selectedPublisherShelf.collectAsState()
    val onlyInteresting by vm.onlyInteresting.collectAsState()
    val newAdditionsDays by vm.newAdditionsDays.collectAsState()
    val libraryError by vm.libraryError.collectAsState()

    LaunchedEffect(openPlayerSignal) {
        if (openPlayerSignal > 0 && playerState.currentBook != null) {
            showFullPlayer = true
        }
    }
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
            onToggleInteresting = { book -> vm.toggleBookInteresting(book) },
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
                        onClick = { selectedTab = 1; vm.refreshShelves() },
                        icon = { Icon(Icons.Rounded.CollectionsBookmark, contentDescription = "Shelves") },
                        label = { Text("Shelves") },
                    )
                    NavigationBarItem(
                        selected = selectedTab == 2,
                        onClick = { selectedTab = 2; vm.refreshDownloads() },
                        icon = { Icon(Icons.Rounded.DownloadDone, contentDescription = "Downloads") },
                        label = { Text("Downloads") },
                    )
                    NavigationBarItem(
                        selected = selectedTab == 3,
                        onClick = { selectedTab = 3 },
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
                    isLoadingMore = libraryLoadingMore,
                    hasMore = hasMoreLibrary,
                    error = libraryError,
                    searchQuery = searchQuery,
                    sortMode = sortMode,
                    libraryFilter = libraryFilter,
                    onlyInteresting = onlyInteresting,
                    newAdditionsDays = newAdditionsDays,
                    selectedTagShelf = selectedTagShelf,
                    selectedAuthorShelf = selectedAuthorShelf,
                    selectedPublisherShelf = selectedPublisherShelf,
                    interestingCount = shelvesSummary.interestingCount,
                    new30dCount = shelvesSummary.new30dCount,
                    openingBookId = openingBookId,
                    activeDownloads = activeDownloads,
                    onSearchChange = { vm.updateSearchQuery(it) },
                    onSearchSubmit = { vm.refreshLibrary() },
                    onSortChange = { vm.updateSortMode(it) },
                    onFilterChange = { vm.updateLibraryFilter(it) },
                    onSelectInteresting = { vm.selectInterestingShelf(it) },
                    onSelectNewAdditions = { vm.selectNewAdditionsShelf(it) },
                    onSelectTagShelf = { vm.selectTagShelf(it) },
                    onSelectAuthorShelf = { vm.selectAuthorShelf(it) },
                    onClearShelfFilters = { vm.clearCatalogShelfFilters() },
                    onLoadMore = { vm.loadNextLibraryPage() },
                    onRefresh = { vm.refreshLibrary() },
                    onSyncWebDav = { vm.syncAllBookmarksNow() },
                    onPlayBook = { book -> vm.playBook(book) { showFullPlayer = true } },
                    onDownloadBook = { vm.downloadBook(it) },
                    onCancelDownload = { vm.cancelDownload(it) },
                    onToggleInteresting = { vm.toggleBookInteresting(it) },
                    onAddTag = { b, t -> vm.addBookTag(b, t) },
                    onRemoveTag = { b, t -> vm.removeBookTag(b, t) },
                    onToggleFinished = { vm.toggleBookFinished(it) },
                    onResetProgress = { vm.resetBookProgress(it) },
                )

                1 -> ShelvesScreen(
                    shelves = shelvesSummary,
                    isLoading = shelvesLoading,
                    inProgressCount = libraryBooks.count {
                        val bm = it.bookmarkState
                        bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
                    },
                    onRefresh = { vm.refreshShelves(forceRefresh = true) },
                    onOpenInteresting = {
                        vm.selectInterestingShelf(true)
                        selectedTab = 0
                    },
                    onOpenNewAdditions = { days ->
                        vm.selectNewAdditionsShelf(days)
                        selectedTab = 0
                    },
                    onOpenInProgress = {
                        vm.clearCatalogShelfFilters()
                        vm.updateLibraryFilter("in_progress")
                        selectedTab = 0
                    },
                    onOpenTagShelf = { tag ->
                        vm.selectTagShelf(tag)
                        selectedTab = 0
                    },
                    onOpenAuthorShelf = { author ->
                        vm.selectAuthorShelf(author)
                        selectedTab = 0
                    },
                    onOpenPublisherShelf = { pub ->
                        vm.selectPublisherShelf(pub)
                        selectedTab = 0
                    },
                )

                2 -> DownloadsScreen(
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

                3 -> SettingsScreen(
                    settings = settings,
                    webDavTestResult = webDavTestResult,
                    lastSyncStatus = lastSyncStatus,
                    updateStatusText = updateStatusText,
                    storageBytes = storageBytes,
                    onSaveSettings = { next ->
                        vm.settingsStore.update { next }
                        vm.playerController.setAudioEnhancements(next.volumeBoostDb, next.skipSilence)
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
