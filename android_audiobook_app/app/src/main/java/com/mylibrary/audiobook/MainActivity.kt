package com.mylibrary.audiobook

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CollectionsBookmark
import androidx.compose.material.icons.rounded.DownloadDone
import androidx.compose.material.icons.rounded.Headphones
import androidx.compose.material.icons.rounded.RecordVoiceOver
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.mylibrary.audiobook.data.CompanionPdf
import com.mylibrary.audiobook.ui.*

class MainActivity : ComponentActivity() {
    private val openPlayerTrigger = mutableIntStateOf(0)
    private val resumeTrigger = mutableIntStateOf(0)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (intent?.getBooleanExtra(EXTRA_OPEN_NOW_PLAYING, false) == true) {
            openPlayerTrigger.intValue += 1
        }
        setContent {
            MyLibraryAudioTheme {
                MyLibraryAudioRoot(
                    openPlayerSignal = openPlayerTrigger.intValue,
                    resumeSignal = resumeTrigger.intValue,
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        resumeTrigger.intValue += 1
        (application as? MyLibraryAudioApp)?.networkSyncMonitor?.triggerFlush(force = false)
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
    resumeSignal: Int = 0,
    vm: MainViewModel = viewModel(),
) {
    val context = LocalContext.current
    var selectedTab by remember { mutableIntStateOf(0) }
    val tabBackStack = remember { mutableStateListOf<Int>() }
    var cameFromShelves by remember { mutableStateOf(false) }
    var showFullPlayer by remember { mutableStateOf(false) }

    fun navigateToTab(targetTab: Int, fromShelfJump: Boolean = false) {
        if (targetTab != selectedTab) {
            tabBackStack.remove(targetTab)
            tabBackStack.add(selectedTab)
            while (tabBackStack.size > 8) tabBackStack.removeAt(0)
            selectedTab = targetTab
        }
        cameFromShelves = fromShelfJump
    }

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
    LaunchedEffect(resumeSignal) {
        if (resumeSignal > 0) {
            vm.onAppResumed()
        }
    }
    LaunchedEffect(settings.featureShelvesTab, settings.featureReadToMe) {
        if (selectedTab == 1 && !settings.featureShelvesTab) {
            tabBackStack.remove(1)
            selectedTab = 0
        }
        if (selectedTab == 3 && !settings.featureReadToMe) {
            tabBackStack.remove(3)
            selectedTab = 0
        }
        if (!settings.featureShelvesTab) tabBackStack.remove(1)
        if (!settings.featureReadToMe) tabBackStack.remove(3)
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
    val readToMeState by vm.readToMeState.collectAsState()
    val serverChapterCounts by vm.serverChapterCounts.collectAsState()
    val standaloneSyncBook by vm.standaloneSyncBook.collectAsState()
    val standaloneSyncStatus by vm.standaloneSyncStatus.collectAsState()
    val standaloneSyncBusy by vm.standaloneSyncBusy.collectAsState()
    val standaloneSyncFeedback by vm.standaloneSyncFeedback.collectAsState()
    val standaloneSyncFeedbackError by vm.standaloneSyncFeedbackError.collectAsState()
    val linkSearchResults by vm.linkSearchResults.collectAsState()
    val linkSearchLoading by vm.linkSearchLoading.collectAsState()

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

    val hasActiveShelfFilter = onlyInteresting || newAdditionsDays > 0 ||
        !selectedTagShelf.isNullOrBlank() || !selectedAuthorShelf.isNullOrBlank() ||
        !selectedPublisherShelf.isNullOrBlank() || libraryFilter != "all"

    val canNavigateBack = showFullPlayer ||
        (selectedTab == 0 && (cameFromShelves || hasActiveShelfFilter || searchQuery.isNotBlank())) ||
        tabBackStack.isNotEmpty() ||
        selectedTab != 0

    BackHandler(enabled = canNavigateBack) {
        when {
            showFullPlayer -> {
                showFullPlayer = false
            }
            selectedTab == 0 && cameFromShelves -> {
                cameFromShelves = false
                vm.clearCatalogShelfFilters()
                if (tabBackStack.lastOrNull() == 1) {
                    tabBackStack.removeAt(tabBackStack.lastIndex)
                }
                selectedTab = 1
            }
            selectedTab == 0 && hasActiveShelfFilter -> {
                vm.clearCatalogShelfFilters()
            }
            selectedTab == 0 && searchQuery.isNotBlank() -> {
                vm.updateSearchQuery("")
                vm.refreshLibrary()
            }
            tabBackStack.isNotEmpty() -> {
                val prev = tabBackStack.removeAt(tabBackStack.lastIndex)
                selectedTab = prev
            }
            selectedTab != 0 -> {
                selectedTab = 0
            }
        }
    }

    if (showFullPlayer && playerState.currentBook != null) {
        Box(modifier = Modifier.fillMaxSize()) {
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
                onRefreshBookSync = { vm.refreshCurrentBookmarkSync() },
                onRunBookSync = { mode -> vm.syncCurrentBookBookmarks(mode) },
                onRevertBookSync = { histId -> vm.revertCurrentBookSync(histId) },
                linkSearchResults = linkSearchResults,
                linkSearchLoading = linkSearchLoading,
                onSearchEbooksForLink = { q ->
                    playerState.currentBook?.id?.let { vm.searchEbooksForBookLink(it, q) }
                },
                onSetBookEbookLink = { bid, fid, fname, po ->
                    playerState.currentBook?.id?.let {
                        vm.setBookEbookLink(it, bid, fid, fname, po, isStandalone = false)
                    }
                },
                onDeleteBookEbookLink = {
                    playerState.currentBook?.id?.let { vm.deleteBookEbookLink(it, isStandalone = false) }
                },
                onAutoDetectBookEbookLink = {
                    playerState.currentBook?.id?.let { vm.autoDetectBookEbookLink(it, isStandalone = false) }
                },
                readToMeConverting = readToMeState.currentConverting,
                readToMeWaitingCount = readToMeState.waitingJobs.size,
                onOpenReadToMeQueue = {
                    showFullPlayer = false
                    navigateToTab(3)
                    vm.refreshReadToMeQueue(silent = false)
                },
                showMoonSync = settings.featureMoonSync,
                showReadToMe = settings.featureReadToMe,
                showCarBedsideMode = settings.featureCarBedsideMode,
                showSceneIllustrations = settings.featureSceneIllustrations,
                onDeleteDownloadOnly = { book -> vm.deleteDownload(book) },
                onRemoveFromPhone = { book -> vm.removeBookFromPhone(book) },
            )
            SnackbarHost(
                hostState = snackbarHostState,
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .navigationBarsPadding()
                    .padding(horizontal = 16.dp, vertical = 12.dp),
            )
        }
    } else {
    Scaffold(
        containerColor = MyLibColors.BgDeep,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            Column {
                val rtmHead = readToMeState.currentConverting
                if (settings.featureReadToMe && selectedTab != 3 && rtmHead != null) {
                    ReadToMeProgressHintBar(
                        queueState = rtmHead,
                        waitingCount = readToMeState.waitingJobs.size,
                        onClick = {
                            navigateToTab(3)
                            vm.refreshReadToMeQueue(silent = false)
                        },
                    )
                }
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
                        onClick = { navigateToTab(0, fromShelfJump = false) },
                        icon = { Icon(Icons.Rounded.Headphones, contentDescription = "Library") },
                        label = { Text("Library", maxLines = 1) },
                    )
                    if (settings.featureShelvesTab) {
                        NavigationBarItem(
                            selected = selectedTab == 1,
                            onClick = { navigateToTab(1); vm.refreshShelves() },
                            icon = { Icon(Icons.Rounded.CollectionsBookmark, contentDescription = "Shelves") },
                            label = { Text("Shelves", maxLines = 1) },
                        )
                    }
                    NavigationBarItem(
                        selected = selectedTab == 2,
                        onClick = { navigateToTab(2); vm.refreshDownloads() },
                        icon = { Icon(Icons.Rounded.DownloadDone, contentDescription = "Downloads") },
                        label = { Text("Downloads", maxLines = 1) },
                    )
                    if (settings.featureReadToMe) {
                        NavigationBarItem(
                            selected = selectedTab == 3,
                            onClick = { navigateToTab(3); vm.refreshReadToMeQueue(silent = false) },
                            icon = {
                                val qCount = readToMeState.activeQueue.size
                                if (qCount > 0) {
                                    BadgedBox(
                                        badge = {
                                            Badge(containerColor = MyLibColors.Emerald) {
                                                Text("$qCount")
                                            }
                                        }
                                    ) {
                                        Icon(Icons.Rounded.RecordVoiceOver, contentDescription = "Read-to-Me Queue")
                                    }
                                } else {
                                    Icon(Icons.Rounded.RecordVoiceOver, contentDescription = "Read-to-Me Queue")
                                }
                            },
                            label = { Text("Read-to-Me", maxLines = 1) },
                        )
                    }
                    NavigationBarItem(
                        selected = selectedTab == 4,
                        onClick = { navigateToTab(4) },
                        icon = { Icon(Icons.Rounded.Settings, contentDescription = "Settings") },
                        label = { Text("Settings", maxLines = 1) },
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
                    onOpenBook = { book -> vm.playBook(book, autoPlay = false) { showFullPlayer = true } },
                    onPlayBook = { book -> vm.playBook(book, autoPlay = true) { showFullPlayer = true } },
                    onDownloadBook = { vm.downloadBook(it) },
                    onCancelDownload = { vm.cancelDownload(it) },
                    onToggleInteresting = { vm.toggleBookInteresting(it) },
                    onAddTag = { b, t -> vm.addBookTag(b, t) },
                    onRemoveTag = { b, t -> vm.removeBookTag(b, t) },
                    onToggleFinished = { vm.toggleBookFinished(it) },
                    onResetProgress = { vm.resetBookProgress(it) },
                    onDeleteDownloadOnly = { vm.deleteDownload(it) },
                    onRemoveFromPhone = { vm.removeBookFromPhone(it) },
                    onOpenBookSync = { vm.openBookSyncModal(it) },
                    showMoonSync = settings.featureMoonSync,
                )

                1 -> ShelvesScreen(
                    shelves = shelvesSummary,
                    isLoading = shelvesLoading,
                    inProgressCount = libraryBooks.count {
                        val bm = it.bookmarkState
                        bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
                    },
                    finishedCount = libraryBooks.count { it.bookmarkState?.effectivelyFinished == true },
                    unfinishedCount = (shelvesSummary.totalAudiobooks - libraryBooks.count { it.bookmarkState?.effectivelyFinished == true }).coerceAtLeast(0),
                    downloadedCount = downloadedBooks.size + localFolderBooks.size,
                    activeLibraryFilter = libraryFilter,
                    onlyInteresting = onlyInteresting,
                    newAdditionsDays = newAdditionsDays,
                    selectedTagShelf = selectedTagShelf,
                    selectedAuthorShelf = selectedAuthorShelf,
                    selectedPublisherShelf = selectedPublisherShelf,
                    collapsedGroups = settings.collapsedShelfGroups,
                    tagSortMode = settings.tagShelfSortMode,
                    onToggleGroupCollapsed = { key, collapsed -> vm.settingsStore.setShelfGroupCollapsed(key, collapsed) },
                    onSetAllGroupsCollapsed = { keys, collapsed -> vm.settingsStore.setAllShelfGroupsCollapsed(keys, collapsed) },
                    onTagSortModeChange = { mode -> vm.settingsStore.setTagShelfSortMode(mode) },
                    onRefresh = { vm.refreshShelves(forceRefresh = true) },
                    onOpenAllAudiobooks = {
                        vm.clearCatalogShelfFilters()
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenInteresting = {
                        vm.selectInterestingShelf(true)
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenNewAdditions = { days ->
                        vm.selectNewAdditionsShelf(days)
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenInProgress = {
                        vm.clearCatalogShelfFilters()
                        vm.updateLibraryFilter("in_progress")
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenFinished = {
                        vm.clearCatalogShelfFilters()
                        vm.updateLibraryFilter("finished")
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenUnfinished = {
                        vm.clearCatalogShelfFilters()
                        vm.updateLibraryFilter("unfinished")
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenDownloadsTab = {
                        vm.refreshDownloads()
                        navigateToTab(2)
                    },
                    onOpenTagShelf = { tag ->
                        vm.selectTagShelf(tag)
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenAuthorShelf = { author ->
                        vm.selectAuthorShelf(author)
                        navigateToTab(0, fromShelfJump = true)
                    },
                    onOpenPublisherShelf = { pub ->
                        vm.selectPublisherShelf(pub)
                        navigateToTab(0, fromShelfJump = true)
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
                    onOpenBook = { book -> vm.playBook(book, autoPlay = false) { showFullPlayer = true } },
                    onPlayBook = { book -> vm.playBook(book, autoPlay = true) { showFullPlayer = true } },
                    onDeleteAppDownload = { vm.deleteDownload(it) },
                    onRemoveFromPhone = { vm.removeBookFromPhone(it) },
                    onOpenBookSync = { vm.openBookSyncModal(it) },
                    serverChapterCounts = serverChapterCounts,
                    onUpdateDownload = { vm.downloadBook(it) },
                    showMoonSync = settings.featureMoonSync,
                    showOfflineChapterBadges = settings.featureOfflineChapterBadges,
                )

                3 -> ReadToMeQueueScreen(
                    queueState = readToMeState,
                    activeDownloads = activeDownloads,
                    downloadedBookIds = downloadedBooks.mapTo(HashSet()) { it.id },
                    onRefresh = { vm.refreshReadToMeQueue(silent = false) },
                    onPlayAudiobookId = { abId -> vm.playReadToMeAudiobook(abId, autoPlay = true) { showFullPlayer = true } },
                    onDownloadJob = { job -> vm.downloadReadToMeAudiobook(job) },
                    onPrioritizeJob = { jobId -> vm.prioritizeReadToMeJob(jobId) },
                    onCancelJob = { jobId -> vm.cancelReadToMeJob(jobId) },
                    onResumeJob = { job -> vm.resumeReadToMeJob(job) },
                )

                4 -> SettingsScreen(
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
                    onRestoreHiddenBook = { vm.restoreHiddenBook(it) },
                    onRestoreAllHiddenBooks = { vm.restoreAllHiddenBooks() },
                )
            }
        }
    }
    } // end else Scaffold

    // Standalone Audio <-> Moon+ Ebook Bookmark Sync Sheet (launchable from Library or Downloads!)
    val syncBook = standaloneSyncBook
    if (syncBook != null && settings.featureMoonSync) {
        BookmarkSyncSheet(
            bookTitle = syncBook.title,
            syncStatus = standaloneSyncStatus,
            busy = standaloneSyncBusy,
            feedbackMessage = standaloneSyncFeedback,
            feedbackIsError = standaloneSyncFeedbackError,
            onDismiss = { vm.closeBookSyncModal() },
            onRefresh = { vm.refreshStandaloneBookSync() },
            onSync = { mode -> vm.runStandaloneBookSync(mode) },
            onRevert = { histId -> vm.revertStandaloneBookSync(histId) },
            onSyncWebDavAll = { vm.syncAllBookmarksNow() },
            linkSearchResults = linkSearchResults,
            linkSearchLoading = linkSearchLoading,
            onSearchEbooks = { q -> vm.searchEbooksForBookLink(syncBook.id, q) },
            onSetLink = { bid, fid, fname, po ->
                vm.setBookEbookLink(syncBook.id, bid, fid, fname, po, isStandalone = true)
            },
            onDeleteLink = { vm.deleteBookEbookLink(syncBook.id, isStandalone = true) },
            onAutoLink = { vm.autoDetectBookEbookLink(syncBook.id, isStandalone = true) },
        )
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
