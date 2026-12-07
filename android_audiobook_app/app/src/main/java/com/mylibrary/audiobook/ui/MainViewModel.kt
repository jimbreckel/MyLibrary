package com.mylibrary.audiobook.ui

import android.app.Application
import android.content.Context
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.mylibrary.audiobook.BuildConfig
import com.mylibrary.audiobook.MyLibraryAudioApp
import com.mylibrary.audiobook.data.AppSettings
import com.mylibrary.audiobook.data.AppUpdateInfo
import com.mylibrary.audiobook.data.Audiobook
import com.mylibrary.audiobook.data.AudiobookSource
import com.mylibrary.audiobook.data.DownloadProgress
import com.mylibrary.audiobook.player.PlayerUiState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val app = application as MyLibraryAudioApp
    val settingsStore = app.settingsStore
    val playerController = app.playerController
    val bookmarkRepository = app.bookmarkRepository

    val settings: StateFlow<AppSettings> = settingsStore.settings
    val playerState: StateFlow<PlayerUiState> = playerController.state
    val activeDownloads: StateFlow<Map<String, DownloadProgress>> = app.downloader.activeDownloads
    val lastSyncStatus: StateFlow<String> = bookmarkRepository.lastSyncStatus

    private val _libraryBooks = MutableStateFlow<List<Audiobook>>(emptyList())
    val libraryBooks: StateFlow<List<Audiobook>> = _libraryBooks.asStateFlow()

    private val _libraryTotal = MutableStateFlow(0)
    val libraryTotal: StateFlow<Int> = _libraryTotal.asStateFlow()

    private val _libraryLoading = MutableStateFlow(false)
    val libraryLoading: StateFlow<Boolean> = _libraryLoading.asStateFlow()

    private val _libraryError = MutableStateFlow<String?>(null)
    val libraryError: StateFlow<String?> = _libraryError.asStateFlow()

    private val _downloadedBooks = MutableStateFlow<List<Audiobook>>(emptyList())
    val downloadedBooks: StateFlow<List<Audiobook>> = _downloadedBooks.asStateFlow()

    private val _localFolderBooks = MutableStateFlow<List<Audiobook>>(emptyList())
    val localFolderBooks: StateFlow<List<Audiobook>> = _localFolderBooks.asStateFlow()

    private val _downloadsLoading = MutableStateFlow(false)
    val downloadsLoading: StateFlow<Boolean> = _downloadsLoading.asStateFlow()

    private val _searchQuery = MutableStateFlow("")
    val searchQuery: StateFlow<String> = _searchQuery.asStateFlow()

    private val _sortMode = MutableStateFlow("recent")
    val sortMode: StateFlow<String> = _sortMode.asStateFlow()

    private val _openingBookId = MutableStateFlow<String?>(null)
    val openingBookId: StateFlow<String?> = _openingBookId.asStateFlow()

    private val _toastMessage = MutableStateFlow<String?>(null)
    val toastMessage: StateFlow<String?> = _toastMessage.asStateFlow()

    private val _webDavTestResult = MutableStateFlow<String?>(null)
    val webDavTestResult: StateFlow<String?> = _webDavTestResult.asStateFlow()

    private val _storageBytes = MutableStateFlow(0L)
    val storageBytes: StateFlow<Long> = _storageBytes.asStateFlow()

    private val _availableUpdate = MutableStateFlow<AppUpdateInfo?>(null)
    val availableUpdate: StateFlow<AppUpdateInfo?> = _availableUpdate.asStateFlow()

    private val _updateStatusText = MutableStateFlow("Installed: v${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})")
    val updateStatusText: StateFlow<String> = _updateStatusText.asStateFlow()

    private val _updateDownloadProgress = MutableStateFlow<Float?>(null)
    val updateDownloadProgress: StateFlow<Float?> = _updateDownloadProgress.asStateFlow()

    init {
        refreshDownloads()
        refreshLibrary()
        if (settingsStore.current.autoCheckUpdates) {
            checkForUpdates(manual = false)
        }
    }

    fun clearToast() {
        _toastMessage.value = null
    }

    fun updateSearchQuery(q: String) {
        _searchQuery.value = q
    }

    fun updateSortMode(mode: String) {
        _sortMode.value = mode
        refreshLibrary()
    }

    fun refreshLibrary() {
        viewModelScope.launch {
            _libraryLoading.value = true
            _libraryError.value = null
            val downloadedIds = withContext(Dispatchers.IO) { app.downloader.downloadedBookIds() }
            val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
            val res = app.apiClient.fetchAudiobookList(
                query = _searchQuery.value.trim(),
                sort = _sortMode.value,
                page = 1,
                perPage = 150,
            )
            res.onSuccess { (items, total) ->
                _libraryBooks.value = items.map { book ->
                    val mergedBm = com.mylibrary.audiobook.data.mergeBookmarkStates(localBms[book.webdavKey], book.bookmarkState)
                    book.copy(
                        isDownloaded = book.id in downloadedIds,
                        bookmarkState = mergedBm,
                    )
                }
                _libraryTotal.value = total
            }.onFailure { err ->
                _libraryError.value = err.message ?: "Failed to reach MyLibrary server"
            }
            _libraryLoading.value = false
        }
    }

    fun refreshDownloads() {
        viewModelScope.launch {
            _downloadsLoading.value = true
            val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
            val appDownloaded = withContext(Dispatchers.IO) { app.downloader.listDownloadedBooks(localBms) }
            val localScans = app.localScanner.scanLocalDownloads(localBms)
            _downloadedBooks.value = appDownloaded
            _localFolderBooks.value = localScans
            _storageBytes.value = withContext(Dispatchers.IO) { app.downloader.totalStorageBytes() }
            _downloadsLoading.value = false
        }
    }

    /**
     * Play any audiobook — seamlessly preferring a downloaded offline copy when available,
     * otherwise fetching chapters from MyLibrary or playing directly from local Downloads.
     */
    fun playBook(book: Audiobook, onOpened: () -> Unit = {}) {
        viewModelScope.launch {
            _openingBookId.value = book.id
            try {
                // Prefer local downloaded copy if this MyLibrary book is already downloaded
                if (book.source == AudiobookSource.MYLIBRARY_STREAM && app.downloader.isDownloaded(book.id)) {
                    val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
                    val offlineCopy = withContext(Dispatchers.IO) {
                        app.downloader.listDownloadedBooks(localBms).firstOrNull { it.id == book.id }
                    }
                    if (offlineCopy != null && offlineCopy.chapters.isNotEmpty()) {
                        playerController.openAudiobook(offlineCopy, autoPlay = true)
                        onOpened()
                        return@launch
                    }
                }

                if (book.chapters.isNotEmpty()) {
                    playerController.openAudiobook(book, autoPlay = true)
                    onOpened()
                    return@launch
                }

                val detailRes = app.apiClient.fetchAudiobookDetail(book.id)
                detailRes.onSuccess { fullBook ->
                    if (fullBook.chapters.isEmpty()) {
                        _toastMessage.value = "No audio chapters found for ${fullBook.title}"
                    } else {
                        playerController.openAudiobook(fullBook, autoPlay = true)
                        onOpened()
                    }
                }.onFailure { err ->
                    _toastMessage.value = "Could not load audiobook: ${err.message}"
                }
            } finally {
                _openingBookId.value = null
            }
        }
    }

    fun downloadBook(book: Audiobook) {
        _toastMessage.value = "Downloading ${book.title} for offline playback..."
        app.downloader.startDownload(viewModelScope, book) {
            viewModelScope.launch {
                _toastMessage.value = "Downloaded: ${book.title}"
                refreshDownloads()
                refreshLibrary()
            }
        }
    }

    fun cancelDownload(bookId: String) {
        app.downloader.cancelDownload(bookId)
    }

    fun deleteDownload(book: Audiobook) {
        viewModelScope.launch(Dispatchers.IO) {
            app.downloader.deleteDownload(book.id)
            withContext(Dispatchers.Main) {
                _toastMessage.value = "Removed offline download: ${book.title}"
                refreshDownloads()
                refreshLibrary()
            }
        }
    }

    fun addLocalDownloadsFolder(uri: Uri) {
        settingsStore.addLocalFolderUri(uri.toString())
        refreshDownloads()
        _toastMessage.value = "Added local Downloads folder"
    }

    fun removeLocalDownloadsFolder(uriStr: String) {
        settingsStore.removeLocalFolderUri(uriStr)
        refreshDownloads()
    }

    fun testWebDavConnection() {
        viewModelScope.launch {
            _webDavTestResult.value = "Testing WebDAV connection..."
            val res = app.webDavClient.testConnection()
            _webDavTestResult.value = res.fold(
                onSuccess = { "✓ $it" },
                onFailure = { "✕ ${it.message}" }
            )
        }
    }

    fun syncAllBookmarksNow() {
        viewModelScope.launch {
            _toastMessage.value = "Syncing bookmarks with WebDAV..."
            val res = bookmarkRepository.syncAllWithWebDav()
            _toastMessage.value = res.fold(
                onSuccess = { "✓ $it" },
                onFailure = { "✕ WebDAV sync failed: ${it.message}" }
            )
            refreshDownloads()
            refreshLibrary()
        }
    }

    fun checkForUpdates(manual: Boolean = true) {
        viewModelScope.launch {
            if (manual) _updateStatusText.value = "Checking network for updates..."
            val res = app.appUpdater.checkForUpdate()
            res.onSuccess { info ->
                when {
                    info != null && info.isNewerThanInstalled -> {
                        _availableUpdate.value = info
                        _updateStatusText.value = "Update available: v${info.versionName} (build ${info.versionCode})"
                    }
                    info != null -> {
                        _availableUpdate.value = null
                        _updateStatusText.value = "✓ Up to date — v${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})"
                        if (manual) _toastMessage.value = "MyLibrary Audio is up to date (v${BuildConfig.VERSION_NAME})"
                    }
                    else -> {
                        _updateStatusText.value = "v${BuildConfig.VERSION_NAME} (no update manifest found)"
                        if (manual) _toastMessage.value = "No update manifest published yet"
                    }
                }
            }.onFailure { err ->
                if (manual) {
                    _updateStatusText.value = "Update check failed: ${err.message}"
                    _toastMessage.value = "Could not check for updates: ${err.message}"
                }
            }
        }
    }

    fun dismissUpdateDialog() {
        if (_updateDownloadProgress.value == null) {
            _availableUpdate.value = null
        }
    }

    fun downloadAndInstallUpdate(activityContext: Context) {
        val info = _availableUpdate.value ?: return
        if (!app.appUpdater.canInstallPackages()) {
            _toastMessage.value = "Allow 'Install unknown apps' for MyLibrary Audio, then tap Update again"
            app.appUpdater.openInstallPermissionSettings(activityContext)
            return
        }
        if (_updateDownloadProgress.value != null) return
        viewModelScope.launch {
            _updateDownloadProgress.value = 0f
            val res = app.appUpdater.downloadApk(info) { dl, total ->
                val frac = if (total > 0L) (dl.toFloat() / total.toFloat()).coerceIn(0f, 1f) else 0.5f
                _updateDownloadProgress.value = frac
            }
            _updateDownloadProgress.value = null
            res.onSuccess { apkFile ->
                _availableUpdate.value = null
                app.appUpdater.launchInstaller(activityContext, apkFile)
            }.onFailure { err ->
                _toastMessage.value = "Update download failed: ${err.message}"
            }
        }
    }

    override fun onCleared() {
        super.onCleared()
        playerController.persistPosition()
    }
}
