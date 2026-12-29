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
import com.mylibrary.audiobook.data.AudiobookShelvesSummary
import com.mylibrary.audiobook.data.AudiobookSource
import com.mylibrary.audiobook.data.BookmarkState
import com.mylibrary.audiobook.data.BookmarkSyncStatus
import com.mylibrary.audiobook.data.DownloadProgress
import com.mylibrary.audiobook.data.EbookLinkSearchResult
import com.mylibrary.audiobook.data.ReadToMeJob
import com.mylibrary.audiobook.data.ReadToMeQueueState
import com.mylibrary.audiobook.data.computeWebDavBookKey
import com.mylibrary.audiobook.player.PlayerUiState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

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

    private val _libraryLoadingMore = MutableStateFlow(false)
    val libraryLoadingMore: StateFlow<Boolean> = _libraryLoadingMore.asStateFlow()

    private val _hasMoreLibrary = MutableStateFlow(false)
    val hasMoreLibrary: StateFlow<Boolean> = _hasMoreLibrary.asStateFlow()

    private val _libraryFilter = MutableStateFlow("all")
    val libraryFilter: StateFlow<String> = _libraryFilter.asStateFlow()

    private val _shelvesSummary = MutableStateFlow(AudiobookShelvesSummary())
    val shelvesSummary: StateFlow<AudiobookShelvesSummary> = _shelvesSummary.asStateFlow()

    private val _shelvesLoading = MutableStateFlow(false)
    val shelvesLoading: StateFlow<Boolean> = _shelvesLoading.asStateFlow()

    private val _selectedTagShelf = MutableStateFlow<String?>(null)
    val selectedTagShelf: StateFlow<String?> = _selectedTagShelf.asStateFlow()

    private val _selectedAuthorShelf = MutableStateFlow<String?>(null)
    val selectedAuthorShelf: StateFlow<String?> = _selectedAuthorShelf.asStateFlow()

    private val _selectedPublisherShelf = MutableStateFlow<String?>(null)
    val selectedPublisherShelf: StateFlow<String?> = _selectedPublisherShelf.asStateFlow()

    private val _onlyInteresting = MutableStateFlow(false)
    val onlyInteresting: StateFlow<Boolean> = _onlyInteresting.asStateFlow()

    private val _newAdditionsDays = MutableStateFlow(0)
    val newAdditionsDays: StateFlow<Int> = _newAdditionsDays.asStateFlow()

    private var currentLibraryPage = 1
    private val libraryPageSize = 60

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

    private val _readToMeState = MutableStateFlow(ReadToMeQueueState())
    val readToMeState: StateFlow<ReadToMeQueueState> = _readToMeState.asStateFlow()

    private val _serverChapterCounts = MutableStateFlow<Map<String, Int>>(emptyMap())
    val serverChapterCounts: StateFlow<Map<String, Int>> = _serverChapterCounts.asStateFlow()

    private val notifiedMoonAheadBookIds = mutableSetOf<String>()
    private var lastWifiMaintenanceMs: Long = 0L

    private val _standaloneSyncBook = MutableStateFlow<Audiobook?>(null)
    val standaloneSyncBook: StateFlow<Audiobook?> = _standaloneSyncBook.asStateFlow()

    private val _standaloneSyncStatus = MutableStateFlow<BookmarkSyncStatus?>(null)
    val standaloneSyncStatus: StateFlow<BookmarkSyncStatus?> = _standaloneSyncStatus.asStateFlow()

    private val _standaloneSyncBusy = MutableStateFlow(false)
    val standaloneSyncBusy: StateFlow<Boolean> = _standaloneSyncBusy.asStateFlow()

    private val _standaloneSyncFeedback = MutableStateFlow<String?>(null)
    val standaloneSyncFeedback: StateFlow<String?> = _standaloneSyncFeedback.asStateFlow()

    private val _standaloneSyncFeedbackError = MutableStateFlow(false)
    val standaloneSyncFeedbackError: StateFlow<Boolean> = _standaloneSyncFeedbackError.asStateFlow()

    private val _linkSearchResults = MutableStateFlow<EbookLinkSearchResult?>(null)
    val linkSearchResults: StateFlow<EbookLinkSearchResult?> = _linkSearchResults.asStateFlow()

    private val _linkSearchLoading = MutableStateFlow(false)
    val linkSearchLoading: StateFlow<Boolean> = _linkSearchLoading.asStateFlow()

    private var lastAutoUpdateCheckMs: Long = 0L
    private var playBookJob: Job? = null

    init {
        refreshDownloads()
        refreshLibrary()
        startReadToMePoller()
        if (settingsStore.current.autoCheckUpdates) {
            checkForUpdates(manual = false)
        }
    }

    private fun startReadToMePoller() {
        viewModelScope.launch {
            while (isActive) {
                refreshReadToMeQueue(silent = true)
                val hasActive = _readToMeState.value.activeQueue.isNotEmpty()
                delay(if (hasActive) 4_500L else 25_000L)
            }
        }
    }

    suspend fun refreshReadToMeQueueSuspend(silent: Boolean = true) {
        if (!settingsStore.current.featureReadToMe) return
        if (!silent) {
            _readToMeState.value = _readToMeState.value.copy(isLoading = true, error = null)
        }
        val res = app.apiClient.fetchReadToMeQueue()
        res.onSuccess { (activeQ, allJobs) ->
            _readToMeState.value = ReadToMeQueueState(
                activeQueue = activeQ,
                recentJobs = allJobs,
                isLoading = false,
                error = null,
            )
            val nextCounts = _serverChapterCounts.value.toMutableMap()
            (activeQ + allJobs).forEach { j ->
                if (j.audiobookItemId.isNotBlank() && j.completedChapters > 0) {
                    val prev = nextCounts[j.audiobookItemId] ?: 0
                    if (j.completedChapters > prev) nextCounts[j.audiobookItemId] = j.completedChapters
                }
            }
            if (nextCounts.size != _serverChapterCounts.value.size || nextCounts != _serverChapterCounts.value) {
                _serverChapterCounts.value = nextCounts
            }
            runWifiOfflineMaintenance()
        }.onFailure { err ->
            _readToMeState.value = _readToMeState.value.copy(
                isLoading = false,
                error = if (silent) _readToMeState.value.error else (err.message ?: "Could not reach server"),
            )
        }
    }

    fun refreshReadToMeQueue(silent: Boolean = false) {
        viewModelScope.launch {
            refreshReadToMeQueueSuspend(silent = silent)
        }
    }

    fun cancelReadToMeJob(jobId: Int) {
        viewModelScope.launch {
            app.apiClient.controlReadToMeJob(action = "cancel", jobId = jobId).onSuccess { (activeQ, allJobs) ->
                _readToMeState.value = ReadToMeQueueState(activeQueue = activeQ, recentJobs = allJobs)
                _toastMessage.value = "Updated Read-to-Me queue"
            }.onFailure { err ->
                _toastMessage.value = "Cancel failed: ${err.message}"
            }
        }
    }

    fun prioritizeReadToMeJob(jobId: Int) {
        viewModelScope.launch {
            app.apiClient.controlReadToMeJob(action = "move_top", jobId = jobId).onSuccess { (activeQ, allJobs) ->
                _readToMeState.value = ReadToMeQueueState(activeQueue = activeQ, recentJobs = allJobs)
                _toastMessage.value = "Moved to front of Read-to-Me queue"
            }.onFailure { err ->
                _toastMessage.value = "Reorder failed: ${err.message}"
            }
        }
    }

    fun resumeReadToMeJob(job: ReadToMeJob) {
        if (job.bookItemId.isBlank()) return
        viewModelScope.launch {
            app.apiClient.controlReadToMeJob(
                action = "start",
                bookItemId = job.bookItemId,
                voice = job.voice,
                rate = job.rate,
            ).onSuccess { (activeQ, allJobs) ->
                _readToMeState.value = ReadToMeQueueState(activeQueue = activeQ, recentJobs = allJobs)
                _toastMessage.value = "Queued ${job.title} for Read-to-Me"
            }.onFailure { err ->
                _toastMessage.value = "Could not queue: ${err.message}"
            }
        }
    }

    fun playReadToMeAudiobook(audiobookId: String, autoPlay: Boolean = true, onOpened: () -> Unit = {}) {
        if (audiobookId.isBlank()) return
        val existing = _libraryBooks.value.firstOrNull { it.id == audiobookId }
            ?: _downloadedBooks.value.firstOrNull { it.id == audiobookId }
        if (existing != null) {
            playBook(existing, autoPlay = autoPlay, onOpened = onOpened)
            return
        }
        val stub = Audiobook(
            id = audiobookId,
            webdavKey = computeWebDavBookKey(itemId = audiobookId),
            title = "Audiobook",
        )
        playBook(stub, autoPlay = autoPlay, onOpened = onOpened)
    }

    fun downloadReadToMeAudiobook(job: ReadToMeJob) {
        if (job.audiobookItemId.isBlank()) return
        val stub = Audiobook(
            id = job.audiobookItemId,
            webdavKey = computeWebDavBookKey(title = job.title, filePath = job.outputDir, itemId = job.audiobookItemId),
            title = job.title,
            authors = job.authors,
            publisher = "Read-to-Me Neural Audio",
            dirPath = job.outputDir,
            isDownloaded = _downloadedBooks.value.any { it.id == job.audiobookItemId },
        )
        downloadBook(stub)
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

    fun updateLibraryFilter(filter: String) {
        _libraryFilter.value = filter
    }

    fun refreshShelves(forceRefresh: Boolean = false) {
        viewModelScope.launch {
            _shelvesLoading.value = true
            app.apiClient.fetchShelvesSummary(forceRefresh = forceRefresh).onSuccess {
                _shelvesSummary.value = it
            }
            _shelvesLoading.value = false
        }
    }

    fun selectTagShelf(tag: String?) {
        _selectedTagShelf.value = tag
        _selectedAuthorShelf.value = null
        _selectedPublisherShelf.value = null
        _onlyInteresting.value = false
        _newAdditionsDays.value = 0
        refreshLibrary()
    }

    fun selectAuthorShelf(author: String?) {
        _selectedAuthorShelf.value = author
        _selectedTagShelf.value = null
        _selectedPublisherShelf.value = null
        _onlyInteresting.value = false
        _newAdditionsDays.value = 0
        refreshLibrary()
    }

    fun selectPublisherShelf(publisher: String?) {
        _selectedPublisherShelf.value = publisher
        _selectedTagShelf.value = null
        _selectedAuthorShelf.value = null
        _onlyInteresting.value = false
        _newAdditionsDays.value = 0
        refreshLibrary()
    }

    fun selectInterestingShelf(enabled: Boolean) {
        _onlyInteresting.value = enabled
        if (enabled) {
            _selectedTagShelf.value = null
            _selectedAuthorShelf.value = null
            _selectedPublisherShelf.value = null
            _newAdditionsDays.value = 0
        }
        refreshLibrary()
    }

    fun selectNewAdditionsShelf(days: Int) {
        _newAdditionsDays.value = days
        if (days > 0) {
            _sortMode.value = "added"
            _selectedTagShelf.value = null
            _selectedAuthorShelf.value = null
            _selectedPublisherShelf.value = null
            _onlyInteresting.value = false
        }
        refreshLibrary()
    }

    fun clearCatalogShelfFilters() {
        _selectedTagShelf.value = null
        _selectedAuthorShelf.value = null
        _selectedPublisherShelf.value = null
        _onlyInteresting.value = false
        _newAdditionsDays.value = 0
        _libraryFilter.value = "all"
        refreshLibrary()
    }

    fun toggleBookInteresting(book: Audiobook) {
        if (book.source == AudiobookSource.LOCAL_DOWNLOADS) {
            _toastMessage.value = "Interesting sync is for NAS catalog audiobooks"
            return
        }
        viewModelScope.launch {
            val res = app.apiClient.toggleInterestingOnServer(book.id, targetState = !book.isInteresting)
            res.onSuccess { newVal ->
                _libraryBooks.value = _libraryBooks.value.map {
                    if (it.id == book.id) it.copy(isInteresting = newVal) else it
                }.let { list ->
                    if (_onlyInteresting.value && !newVal) list.filterNot { it.id == book.id } else list
                }
                playerController.updateCurrentBookInteresting(book.id, newVal)
                _toastMessage.value = if (newVal) "★ Added to Interesting: ${book.title}" else "Removed from Interesting: ${book.title}"
                refreshShelves(forceRefresh = false)
            }.onFailure { err ->
                _toastMessage.value = "Failed to update Interesting: ${err.message}"
            }
        }
    }

    fun addBookTag(book: Audiobook, tag: String) {
        val clean = tag.trim()
        if (clean.isBlank()) return
        viewModelScope.launch {
            val res = app.apiClient.modifyTagOnServer(book.id, clean, remove = false)
            res.onSuccess { updatedTags ->
                _libraryBooks.value = _libraryBooks.value.map {
                    if (it.id == book.id) it.copy(tags = updatedTags) else it
                }
                _toastMessage.value = "Added tag \"$clean\" to ${book.title}"
                refreshShelves(forceRefresh = false)
            }.onFailure { err ->
                _toastMessage.value = "Tag update failed: ${err.message}"
            }
        }
    }

    fun removeBookTag(book: Audiobook, tag: String) {
        viewModelScope.launch {
            val res = app.apiClient.modifyTagOnServer(book.id, tag, remove = true)
            res.onSuccess { updatedTags ->
                _libraryBooks.value = _libraryBooks.value.map {
                    if (it.id == book.id) it.copy(tags = updatedTags) else it
                }
                _toastMessage.value = "Removed tag \"$tag\""
                refreshShelves(forceRefresh = false)
            }.onFailure { err ->
                _toastMessage.value = "Tag removal failed: ${err.message}"
            }
        }
    }

    fun refreshLibrary() {
        viewModelScope.launch {
            _libraryLoading.value = true
            _libraryError.value = null
            currentLibraryPage = 1
            //Opportunistically flush any offline-queued bookmarks when talking to the server
            launch(Dispatchers.IO) { runCatching { bookmarkRepository.flushDirtyBookmarksIfNeeded() } }
            val downloadedIds = withContext(Dispatchers.IO) { app.downloader.downloadedBookIds() }
            val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
            val res = app.apiClient.fetchAudiobookCatalogPage(
                query = _searchQuery.value.trim(),
                sort = _sortMode.value,
                page = 1,
                perPage = libraryPageSize,
                onlyInteresting = _onlyInteresting.value,
                newDays = _newAdditionsDays.value,
                tagFilter = _selectedTagShelf.value.orEmpty(),
                authorFilter = _selectedAuthorShelf.value.orEmpty(),
                publisherFilter = _selectedPublisherShelf.value.orEmpty(),
                includeShelves = true,
            )
            res.onSuccess { pageRes ->
                val curSettings = settingsStore.current
                val mapped = pageRes.items
                    .filterNot { curSettings.isBookHidden(it) }
                    .map { book ->
                        val mergedBm = com.mylibrary.audiobook.data.mergeBookmarkStates(localBms[book.webdavKey], book.bookmarkState)
                        book.copy(
                            isDownloaded = book.id in downloadedIds,
                            bookmarkState = mergedBm,
                        )
                    }
                _libraryBooks.value = mapped
                _libraryTotal.value = pageRes.total
                _hasMoreLibrary.value = pageRes.hasMore
                pageRes.shelves?.let { _shelvesSummary.value = it }
            }.onFailure { err ->
                _libraryError.value = err.message ?: "Failed to reach MyLibrary server"
            }
            _libraryLoading.value = false
        }
    }

    fun loadNextLibraryPage() {
        if (_libraryLoading.value || _libraryLoadingMore.value || !_hasMoreLibrary.value) return
        viewModelScope.launch {
            _libraryLoadingMore.value = true
            val nextPage = currentLibraryPage + 1
            val downloadedIds = withContext(Dispatchers.IO) { app.downloader.downloadedBookIds() }
            val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
            val res = app.apiClient.fetchAudiobookCatalogPage(
                query = _searchQuery.value.trim(),
                sort = _sortMode.value,
                page = nextPage,
                perPage = libraryPageSize,
                onlyInteresting = _onlyInteresting.value,
                newDays = _newAdditionsDays.value,
                tagFilter = _selectedTagShelf.value.orEmpty(),
                authorFilter = _selectedAuthorShelf.value.orEmpty(),
                publisherFilter = _selectedPublisherShelf.value.orEmpty(),
                includeShelves = false,
            )
            res.onSuccess { pageRes ->
                if (pageRes.items.isNotEmpty()) {
                    currentLibraryPage = nextPage
                    val curSettings = settingsStore.current
                    val existingIds = _libraryBooks.value.mapTo(HashSet()) { it.id }
                    val newOnes = pageRes.items
                        .filterNot { it.id in existingIds || curSettings.isBookHidden(it) }
                        .map { book ->
                            val mergedBm = com.mylibrary.audiobook.data.mergeBookmarkStates(localBms[book.webdavKey], book.bookmarkState)
                            book.copy(
                                isDownloaded = book.id in downloadedIds,
                                bookmarkState = mergedBm,
                            )
                        }
                    val combined = _libraryBooks.value + newOnes
                    _libraryBooks.value = combined
                    _libraryTotal.value = pageRes.total
                    _hasMoreLibrary.value = pageRes.hasMore
                } else {
                    _hasMoreLibrary.value = false
                }
            }
            _libraryLoadingMore.value = false
        }
    }

    fun toggleBookFinished(book: Audiobook) {
        viewModelScope.launch {
            val nextFinished = !(book.bookmarkState?.effectivelyFinished == true)
            val updatedBm = bookmarkRepository.setBookFinished(book, nextFinished)
            _libraryBooks.value = _libraryBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _downloadedBooks.value = _downloadedBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _localFolderBooks.value = _localFolderBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _toastMessage.value = if (nextFinished) "Marked finished: ${book.title}" else "Marked unfinished: ${book.title}"
        }
    }

    fun resetBookProgress(book: Audiobook) {
        viewModelScope.launch {
            val updatedBm = bookmarkRepository.resetBookProgress(book)
            _libraryBooks.value = _libraryBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _downloadedBooks.value = _downloadedBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _localFolderBooks.value = _localFolderBooks.value.map {
                if (it.webdavKey == book.webdavKey) it.copy(bookmarkState = updatedBm) else it
            }
            _toastMessage.value = "Reset progress: ${book.title}"
        }
    }

    fun refreshDownloads() {
        viewModelScope.launch {
            _downloadsLoading.value = true
            val curSettings = settingsStore.current
            val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
            val appDownloaded = withContext(Dispatchers.IO) {
                app.downloader.listDownloadedBooks(localBms).filterNot { curSettings.isBookHidden(it) }
            }
            val localScans = app.localScanner.scanLocalDownloads(localBms)
            _downloadedBooks.value = appDownloaded
            _localFolderBooks.value = localScans
            _storageBytes.value = withContext(Dispatchers.IO) { app.downloader.totalStorageBytes() }
            _downloadsLoading.value = false
        }
    }

    private fun isReadToMeAudiobook(book: Audiobook): Boolean =
        book.dirPath.contains("[Read-to-Me]", ignoreCase = true) ||
            book.publisher.contains("Read-to-Me", ignoreCase = true)

    /**
     * Play any audiobook — seamlessly preferring a downloaded offline copy when available
     * (unless the server has newer synthesized Read-to-Me chapters), otherwise fetching
     * chapters from MyLibrary or playing directly from local Downloads.
     */
    fun playBook(book: Audiobook, autoPlay: Boolean = false, onOpened: () -> Unit = {}) {
        playBookJob?.cancel()
        playBookJob = viewModelScope.launch {
            _openingBookId.value = book.id
            try {
                val isRtm = isReadToMeAudiobook(book)
                val likelyOffline = app.apiClient.isLikelyOffline()

                // Prefer local downloaded copy immediately; only check for newer Read-to-Me chapters when online
                if ((book.source == AudiobookSource.MYLIBRARY_STREAM || book.source == AudiobookSource.MYLIBRARY_DOWNLOADED) &&
                    app.downloader.isDownloaded(book.id)
                ) {
                    val localBms = withContext(Dispatchers.IO) { bookmarkRepository.loadAllLocal() }
                    val offlineCopy = withContext(Dispatchers.IO) {
                        app.downloader.listDownloadedBooks(localBms).firstOrNull { it.id == book.id }
                    }
                    if (offlineCopy != null && offlineCopy.chapters.isNotEmpty()) {
                        if (isRtm && !likelyOffline) {
                            val freshBook = withTimeoutOrNull(2500L) {
                                app.apiClient.fetchAudiobookDetail(book.id).getOrNull()
                            }
                            if (freshBook != null && freshBook.chapters.size > offlineCopy.chapters.size) {
                                // Hybrid playback: keep local file:// URIs for all downloaded chapters,
                                // stream only newly synthesized chapters beyond the offline copy
                                val hybridChapters = offlineCopy.chapters + freshBook.chapters.drop(offlineCopy.chapters.size)
                                val hybridBook = offlineCopy.copy(
                                    chapters = hybridChapters,
                                    totalDurationSec = maxOf(offlineCopy.totalDurationSec, freshBook.totalDurationSec),
                                    source = AudiobookSource.MYLIBRARY_DOWNLOADED,
                                    sceneIllustrations = freshBook.sceneIllustrations.ifEmpty { offlineCopy.sceneIllustrations },
                                )
                                playerController.openAudiobook(hybridBook, autoPlay = autoPlay)
                                refreshBookmarkSyncForBook(hybridBook.id)
                                _toastMessage.value = "Loaded offline Ch.1–${offlineCopy.chapters.size} + ${freshBook.chapters.size - offlineCopy.chapters.size} new Read-to-Me chapter(s) (re-download to save all)"
                                onOpened()
                                return@launch
                            }
                        }
                        playerController.openAudiobook(offlineCopy, autoPlay = autoPlay)
                        if (!likelyOffline) {
                            refreshBookmarkSyncForBook(offlineCopy.id)
                        }
                        onOpened()
                        return@launch
                    }
                }

                if (book.chapters.isNotEmpty() && !(isRtm && book.source == AudiobookSource.MYLIBRARY_STREAM)) {
                    playerController.openAudiobook(book, autoPlay = autoPlay)
                    if (book.source != AudiobookSource.LOCAL_DOWNLOADS && !likelyOffline) {
                        refreshBookmarkSyncForBook(book.id)
                    }
                    onOpened()
                    return@launch
                }

                val detailRes = app.apiClient.fetchAudiobookDetail(book.id)
                detailRes.onSuccess { fullBook ->
                    if (fullBook.chapters.isEmpty()) {
                        _toastMessage.value = "No audio chapters found for ${fullBook.title}"
                    } else {
                        playerController.openAudiobook(fullBook, autoPlay = autoPlay)
                        if (!app.apiClient.isLikelyOffline()) {
                            refreshBookmarkSyncForBook(fullBook.id)
                        }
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
        _toastMessage.value = if (book.isDownloaded) {
            "Re-downloading latest chapters for ${book.title}..."
        } else {
            "Downloading ${book.title} for offline playback..."
        }
        // Pass empty chapters so AudiobookDownloader always queries the freshest server chapter list
        app.downloader.startDownload(viewModelScope, book.copy(chapters = emptyList())) {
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

    /**
     * Completely removes `book` from this phone app (stops/closes player if active, deletes any offline
     * or local phone files, clears local cached bookmark JSON, and hides it on this phone) WITHOUT
     * touching the MyLibrary server or WebDAV copy.
     */
    fun removeBookFromPhone(book: Audiobook) {
        viewModelScope.launch {
            playerController.closeBookIfMatching(book.id, book.webdavKey)
            settingsStore.hideBookOnPhone(book)
            _libraryBooks.value = _libraryBooks.value.filterNot {
                it.id == book.id || (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey)
            }
            _downloadedBooks.value = _downloadedBooks.value.filterNot {
                it.id == book.id || (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey)
            }
            _localFolderBooks.value = _localFolderBooks.value.filterNot {
                it.id == book.id || (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey)
            }
            withContext(Dispatchers.IO) {
                if (book.source == AudiobookSource.LOCAL_DOWNLOADS) {
                    app.localScanner.deleteLocalPhoneBookFiles(book)
                } else {
                    app.downloader.deleteDownload(book.id)
                }
                bookmarkRepository.deleteLocalOnly(book.webdavKey)
            }
            _storageBytes.value = withContext(Dispatchers.IO) { app.downloader.totalStorageBytes() }
            _toastMessage.value = "Removed from this phone (server untouched): ${book.title}"
        }
    }

    fun restoreHiddenBook(entry: com.mylibrary.audiobook.data.HiddenPhoneBook) {
        settingsStore.restoreHiddenBook(entry)
        _toastMessage.value = "Restored to phone app: ${entry.title}"
        refreshDownloads()
        refreshLibrary()
    }

    fun restoreAllHiddenBooks() {
        settingsStore.restoreAllHiddenBooks()
        _toastMessage.value = "Restored all hidden books to phone app"
        refreshDownloads()
        refreshLibrary()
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
            _webDavTestResult.value = "Testing MyLibrary & WebDAV bookmark sync..."
            val srvRes = app.apiClient.fetchAllServerWebDavBookmarks()
            if (srvRes.isSuccess) {
                val cnt = srvRes.getOrDefault(emptyMap()).size
                _webDavTestResult.value = "✓ Connected via MyLibrary Server WebDAV bridge ($cnt bookmark file(s) in /webdav/Apps/Audiobooks)"
                return@launch
            }
            val res = app.webDavClient.testConnection()
            _webDavTestResult.value = res.fold(
                onSuccess = { "✓ $it" },
                onFailure = { "✕ ${it.message}" }
            )
        }
    }

    fun onAppResumed() {
        val now = System.currentTimeMillis()
        if (settingsStore.current.autoCheckUpdates && now - lastAutoUpdateCheckMs >= 90_000L) {
            lastAutoUpdateCheckMs = now
            checkForUpdates(manual = false)
        }
        refreshReadToMeQueue(silent = true)
        runWifiOfflineMaintenance()
    }

    private fun runWifiOfflineMaintenance() {
        val now = System.currentTimeMillis()
        if (now - lastWifiMaintenanceMs < 300_000L) return
        if (app.apiClient.isLikelyOffline()) return
        lastWifiMaintenanceMs = now
        val s = settingsStore.current
        viewModelScope.launch(Dispatchers.IO) {
            val localBms = bookmarkRepository.loadAllLocal()
            val downloaded = app.downloader.listDownloadedBooks(localBms)
            val curPlayingId = playerController.state.value.currentBook?.id

            // 1. Auto-prune finished downloads past configured age
            if (s.autoPruneFinishedDownloadsDays > 0) {
                val cutoffEpoch = (System.currentTimeMillis() / 1000.0) - (s.autoPruneFinishedDownloadsDays * 86_400.0)
                var pruned = 0
                for (b in downloaded) {
                    val bm = b.bookmarkState ?: continue
                    if (b.id != curPlayingId && bm.effectivelyFinished && bm.updatedEpoch > 0.0 && bm.updatedEpoch <= cutoffEpoch) {
                        app.downloader.deleteDownload(b.id)
                        pruned++
                    }
                }
                if (pruned > 0) {
                    withContext(Dispatchers.Main) {
                        _toastMessage.value = "Auto-pruned $pruned finished download(s)"
                        refreshDownloads()
                    }
                }
            }

            // 2. Auto-update up to 1 partial Read-to-Me download on Wi-Fi
            if (s.featureReadToMe && s.autoUpdatePartialRtmOnWifi && app.downloader.activeDownloads.value.isEmpty()) {
                val counts = _serverChapterCounts.value
                val partial = downloaded.firstOrNull { b ->
                    isReadToMeAudiobook(b) && (counts[b.id] ?: b.serverChapterCount) > b.chapters.size
                }
                if (partial != null) {
                    withContext(Dispatchers.Main) {
                        downloadBook(partial)
                    }
                    return@launch
                }
            }

            // 3. Auto-download up to 1 newly completed Read-to-Me audiobook on Wi-Fi (opt-in)
            if (s.featureReadToMe && s.autoDownloadCompletedRtmOnWifi && app.downloader.activeDownloads.value.isEmpty()) {
                val newestDone = _readToMeState.value.recentJobs.firstOrNull { j ->
                    j.status == "completed" && j.audiobookItemId.isNotBlank() && !app.downloader.isDownloaded(j.audiobookItemId)
                }
                if (newestDone != null) {
                    withContext(Dispatchers.Main) {
                        downloadReadToMeAudiobook(newestDone)
                    }
                }
            }

            // 4. Auto-pull & cache newly generated AI scene illustrations for downloaded audiobooks on Wi-Fi
            if (s.featureSceneIllustrations) {
                var syncedScenesCount = 0
                for (b in downloaded.filter { it.sceneIllustrations.isEmpty() }.take(4)) {
                    val detail = app.apiClient.fetchAudiobookDetail(b.id).getOrNull() ?: continue
                    if (detail.sceneIllustrations.isNotEmpty()) {
                        val cached = app.downloader.syncSceneIllustrationsForDownload(b.id, detail.sceneIllustrations)
                        playerController.updateCurrentBookSceneIllustrations(b.id, cached)
                        syncedScenesCount++
                    }
                }
                if (syncedScenesCount > 0) {
                    withContext(Dispatchers.Main) {
                        refreshDownloads()
                    }
                }
            }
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

    private suspend fun persistSyncedLinkedEbookLocally(bookId: String, st: BookmarkSyncStatus?) {
        val linked = st?.linkedEbook ?: return
        val targetBook = playerController.state.value.currentBook?.takeIf { it.id == bookId }
            ?: _standaloneSyncBook.value?.takeIf { it.id == bookId }
            ?: _libraryBooks.value.firstOrNull { it.id == bookId }
            ?: _downloadedBooks.value.firstOrNull { it.id == bookId }
            ?: return
        val savedBm = bookmarkRepository.saveLinkedEbook(targetBook, linked)
        _libraryBooks.value = _libraryBooks.value.map {
            if (it.id == targetBook.id || it.webdavKey == targetBook.webdavKey) {
                it.copy(bookmarkState = savedBm, bookmarkSync = st)
            } else it
        }
        _downloadedBooks.value = _downloadedBooks.value.map {
            if (it.id == targetBook.id || it.webdavKey == targetBook.webdavKey) {
                it.copy(bookmarkState = savedBm, bookmarkSync = st)
            } else it
        }
        if (_standaloneSyncBook.value?.id == targetBook.id) {
            _standaloneSyncBook.value = _standaloneSyncBook.value?.copy(bookmarkState = savedBm, bookmarkSync = st)
        }
    }

    fun refreshBookmarkSyncForBook(itemId: String) {
        if (itemId.isBlank() || !settingsStore.current.featureMoonSync) return
        viewModelScope.launch {
            app.apiClient.fetchBookmarkSyncStatus(itemId, includeHistory = true)
                .onSuccess { st ->
                    persistSyncedLinkedEbookLocally(itemId, st)
                    if (playerController.state.value.currentBook?.id == itemId) {
                        playerController.updateBookmarkSyncState(st ?: BookmarkSyncStatus(hasPair = false))
                    }
                    val autoMode = settingsStore.current.moonAutoSyncMode
                    if (st != null && st.hasPair && st.furthestSource == "ebook" && st.diffPct >= 1.0 && autoMode != "off") {
                        if (autoMode == "auto_furthest" && playerController.state.value.currentBook?.id == itemId) {
                            if (notifiedMoonAheadBookIds.add("auto:$itemId")) {
                                syncCurrentBookBookmarks("furthest")
                            }
                        } else if (autoMode == "notify" && notifiedMoonAheadBookIds.add(itemId)) {
                            _toastMessage.value = "Moon+ Reader is ahead (+${String.format("%.1f%%", st.diffPct)}) — tap Sync to jump"
                        }
                    }
                }
                .onFailure {
                    if (playerController.state.value.currentBook?.id == itemId &&
                        playerController.state.value.bookmarkSync == null
                    ) {
                        playerController.updateBookmarkSyncState(BookmarkSyncStatus(hasPair = false))
                    }
                }
        }
    }

    fun openBookSyncModal(book: Audiobook) {
        if (book.source == AudiobookSource.LOCAL_DOWNLOADS || book.id.isBlank()) {
            _toastMessage.value = "Moon+ Ebook sync requires a MyLibrary catalog audiobook"
            return
        }
        _standaloneSyncBook.value = book
        _standaloneSyncStatus.value = book.bookmarkSync
        _standaloneSyncBusy.value = false
        _standaloneSyncFeedback.value = null
        _standaloneSyncFeedbackError.value = false
        _linkSearchResults.value = null
        _linkSearchLoading.value = false
        refreshStandaloneBookSync()
    }

    fun closeBookSyncModal() {
        _standaloneSyncBook.value = null
        _standaloneSyncStatus.value = null
        _standaloneSyncBusy.value = false
        _standaloneSyncFeedback.value = null
        _standaloneSyncFeedbackError.value = false
        _linkSearchResults.value = null
        _linkSearchLoading.value = false
    }

    fun refreshStandaloneBookSync() {
        val book = _standaloneSyncBook.value ?: return
        viewModelScope.launch {
            app.apiClient.fetchBookmarkSyncStatus(book.id, includeHistory = true)
                .onSuccess { st ->
                    persistSyncedLinkedEbookLocally(book.id, st)
                    if (_standaloneSyncBook.value?.id == book.id) {
                        _standaloneSyncStatus.value = st ?: BookmarkSyncStatus(hasPair = false)
                    }
                    if (playerController.state.value.currentBook?.id == book.id) {
                        playerController.updateBookmarkSyncState(st ?: BookmarkSyncStatus(hasPair = false))
                    }
                }
                .onFailure { err ->
                    if (_standaloneSyncBook.value?.id == book.id && _standaloneSyncStatus.value == null) {
                        _standaloneSyncStatus.value = BookmarkSyncStatus(hasPair = false)
                    }
                    _standaloneSyncFeedback.value = "Could not fetch Moon+ sync status: ${err.message}"
                    _standaloneSyncFeedbackError.value = true
                    _toastMessage.value = "Could not fetch Moon+ sync status: ${err.message}"
                }
        }
    }

    fun runStandaloneBookSync(mode: String) {
        val book = _standaloneSyncBook.value ?: return
        viewModelScope.launch {
            _standaloneSyncBusy.value = true
            _standaloneSyncFeedback.value = null
            _standaloneSyncFeedbackError.value = false
            val res = app.apiClient.executeBookmarkSync(book.id, mode)
            _standaloneSyncBusy.value = false
            res.onSuccess { r ->
                _standaloneSyncStatus.value = r.status ?: BookmarkSyncStatus(hasPair = false)
                _standaloneSyncFeedback.value = r.message
                _standaloneSyncFeedbackError.value = false
                if (playerController.state.value.currentBook?.id == book.id) {
                    playerController.updateBookmarkSyncState(r.status)
                    playerController.setBookmarkSyncFeedback(r.message, isError = false)
                }
                val curB = playerController.state.value.currentBook?.takeIf { it.id == book.id }
                val shouldApplyAudio = r.movedAudio || (
                    (mode == "furthest" || mode == "ebook") &&
                        r.status?.furthestSource != "audio" &&
                        (curB == null ||
                            playerController.state.value.chapterIndex != r.newChapterIndex ||
                            kotlin.math.abs(playerController.state.value.positionSec - r.newPositionSec) > 3.0 ||
                            curB.chapters.size <= r.newChapterIndex)
                    )
                if (shouldApplyAudio) {
                    applySyncedAudioToBook(
                        targetBook = curB ?: book,
                        newChapterIndex = r.newChapterIndex,
                        newPositionSec = r.newPositionSec,
                        message = r.message,
                        syncStatus = r.status,
                        openInPlayerIfClosed = true,
                    )
                } else {
                    refreshReadToMeQueue(silent = true)
                }
                _toastMessage.value = r.message
            }.onFailure { err ->
                val cleanErr = err.message ?: "Bookmark sync failed"
                _standaloneSyncFeedback.value = cleanErr
                _standaloneSyncFeedbackError.value = true
                if (playerController.state.value.currentBook?.id == book.id) {
                    playerController.setBookmarkSyncFeedback(cleanErr, isError = true)
                }
                refreshStandaloneBookSync()
                refreshReadToMeQueue(silent = true)
                _toastMessage.value = cleanErr
            }
        }
    }

    fun revertStandaloneBookSync(historyId: Int) {
        val book = _standaloneSyncBook.value ?: return
        viewModelScope.launch {
            _standaloneSyncBusy.value = true
            _standaloneSyncFeedback.value = null
            _standaloneSyncFeedbackError.value = false
            val res = app.apiClient.revertBookmarkSync(historyId)
            _standaloneSyncBusy.value = false
            res.onSuccess { r ->
                _standaloneSyncStatus.value = r.status ?: BookmarkSyncStatus(hasPair = false)
                _standaloneSyncFeedback.value = r.message
                _standaloneSyncFeedbackError.value = false
                if (playerController.state.value.currentBook?.id == book.id) {
                    playerController.updateBookmarkSyncState(r.status)
                    playerController.setBookmarkSyncFeedback(r.message, isError = false)
                }
                if (r.movedAudio) {
                    applySyncedAudioToBook(
                        targetBook = playerController.state.value.currentBook?.takeIf { it.id == book.id } ?: book,
                        newChapterIndex = r.newChapterIndex,
                        newPositionSec = r.newPositionSec,
                        message = r.message,
                        syncStatus = r.status,
                        openInPlayerIfClosed = false,
                    )
                }
                _toastMessage.value = r.message
            }.onFailure { err ->
                val cleanErr = err.message ?: "Revert failed"
                _standaloneSyncFeedback.value = cleanErr
                _standaloneSyncFeedbackError.value = true
                _toastMessage.value = cleanErr
            }
        }
    }

    fun refreshCurrentBookmarkSync() {
        val curId = playerController.state.value.currentBook?.id ?: return
        playerController.setBookmarkSyncFeedback(null, isError = false)
        refreshBookmarkSyncForBook(curId)
    }

    private suspend fun applySyncedAudioToBook(
        targetBook: Audiobook,
        newChapterIndex: Int,
        newPositionSec: Double,
        message: String,
        syncStatus: BookmarkSyncStatus?,
        openInPlayerIfClosed: Boolean = false,
    ) {
        val isRtm = isReadToMeAudiobook(targetBook)
        var effectiveBook = targetBook

        if (targetBook.source != AudiobookSource.LOCAL_DOWNLOADS &&
            (targetBook.chapters.isEmpty() || newChapterIndex >= targetBook.chapters.size || isRtm)
        ) {
            val serverBook = app.apiClient.fetchAudiobookDetail(targetBook.id).getOrNull()
            if (serverBook != null && serverBook.chapters.isNotEmpty()) {
                // Prefer local downloaded copy ONLY if it already contains all server chapters
                val offlineCopy = if (app.downloader.isDownloaded(targetBook.id)) {
                    withContext(Dispatchers.IO) {
                        val localBms = bookmarkRepository.loadAllLocal()
                        app.downloader.listDownloadedBooks(localBms).firstOrNull { it.id == targetBook.id }
                    }
                } else null
                effectiveBook = if (offlineCopy != null && offlineCopy.chapters.size >= serverBook.chapters.size) {
                    offlineCopy
                } else {
                    if (offlineCopy != null && serverBook.chapters.size > offlineCopy.chapters.size) {
                        // Auto-refresh stale offline download in background with all newly built Read-to-Me chapters!
                        app.downloader.startDownload(viewModelScope, serverBook.copy(chapters = emptyList())) {
                            viewModelScope.launch {
                                refreshDownloads()
                                refreshLibrary()
                            }
                        }
                    }
                    serverBook
                }
            }
        } else if (targetBook.chapters.isEmpty() && app.downloader.isDownloaded(targetBook.id)) {
            val offlineCopy = withContext(Dispatchers.IO) {
                val localBms = bookmarkRepository.loadAllLocal()
                app.downloader.listDownloadedBooks(localBms).firstOrNull { it.id == targetBook.id }
            }
            if (offlineCopy != null && offlineCopy.chapters.isNotEmpty()) {
                effectiveBook = offlineCopy
            }
        }

        val curPlayerBook = playerController.state.value.currentBook
        val isInPlayer = curPlayerBook?.id == targetBook.id
        val wasPlaying = isInPlayer && playerController.state.value.isPlaying

        if (effectiveBook.chapters.isNotEmpty()) {
            val safeIdx = newChapterIndex.coerceIn(0, effectiveBook.chapters.lastIndex)
            val targetCh = effectiveBook.chapters[safeIdx]
            val cleanPos = if (targetCh.durationSec > 0.0) {
                newPositionSec.coerceIn(0.0, targetCh.durationSec)
            } else {
                newPositionSec.coerceAtLeast(0.0)
            }
            val totDur = effectiveBook.totalDurationSec.takeIf { it > 0.0 }
                ?: effectiveBook.chapters.sumOf { it.durationSec }
            val totEl = effectiveBook.chapters.take(safeIdx).sumOf { it.durationSec.coerceAtLeast(0.0) } + cleanPos
            val baseBm = curPlayerBook?.takeIf { it.id == targetBook.id }?.bookmarkState
                ?: effectiveBook.bookmarkState
            val rate = if (isInPlayer) playerController.state.value.playbackRate else (baseBm?.playbackRate ?: 1.0f)
            val sleepMins = if (isInPlayer) playerController.state.value.sleepTimer.startedMinutes else (baseBm?.sleepTimerMinutes ?: 30)
            val minEpoch = maxOf(
                baseBm?.updatedEpoch ?: 0.0,
                effectiveBook.bookmarkState?.updatedEpoch ?: 0.0,
                (System.currentTimeMillis() / 1000.0) + 5.0,
            )

            val savedBm = bookmarkRepository.savePosition(
                book = effectiveBook,
                chapterIndex = safeIdx,
                chapterTitle = targetCh.title.ifBlank { "Chapter ${safeIdx + 1}" },
                positionSec = cleanPos,
                totalElapsedSec = totEl,
                totalDurationSec = totDur,
                playbackRate = rate,
                sleepTimerMinutes = sleepMins,
                minUpdatedEpoch = minEpoch,
            )

            // Update in-memory Library & Downloads lists immediately so progress bars & resume labels match
            _libraryBooks.value = _libraryBooks.value.map {
                if (it.id == effectiveBook.id || it.webdavKey == effectiveBook.webdavKey) {
                    it.copy(bookmarkState = savedBm, bookmarkSync = syncStatus ?: it.bookmarkSync)
                } else it
            }
            _downloadedBooks.value = _downloadedBooks.value.map {
                if (it.id == effectiveBook.id || it.webdavKey == effectiveBook.webdavKey) {
                    it.copy(bookmarkState = savedBm, bookmarkSync = syncStatus ?: it.bookmarkSync)
                } else it
            }
            if (_standaloneSyncBook.value?.id == effectiveBook.id) {
                _standaloneSyncBook.value = effectiveBook.copy(bookmarkState = savedBm, bookmarkSync = syncStatus)
            }

            if (isInPlayer) {
                val chapterListChanged = curPlayerBook == null ||
                    curPlayerBook.chapters.size != effectiveBook.chapters.size ||
                    curPlayerBook.source != effectiveBook.source
                if (chapterListChanged) {
                    playerController.openAudiobook(
                        effectiveBook.copy(bookmarkState = savedBm, bookmarkSync = syncStatus),
                        autoPlay = wasPlaying,
                        preferBookBookmarkState = true,
                    )
                    playerController.setBookmarkSyncFeedback(message, isError = false)
                    playerController.dismissMoonAheadBanner()
                } else {
                    playerController.applySyncedAudioPosition(safeIdx, cleanPos, message)
                }
            } else if (openInPlayerIfClosed) {
                playerController.openAudiobook(
                    effectiveBook.copy(bookmarkState = savedBm, bookmarkSync = syncStatus),
                    autoPlay = false,
                    preferBookBookmarkState = true,
                )
                playerController.setBookmarkSyncFeedback(message, isError = false)
                playerController.dismissMoonAheadBanner()
            }
            return
        }

        if (isInPlayer) {
            playerController.applySyncedAudioPosition(newChapterIndex, newPositionSec, message)
        }
    }

    fun syncCurrentBookBookmarks(mode: String) {
        val curBook = playerController.state.value.currentBook ?: return
        if (curBook.source == AudiobookSource.LOCAL_DOWNLOADS) {
            _toastMessage.value = "Ebook sync requires a MyLibrary catalog audiobook"
            return
        }
        viewModelScope.launch {
            playerController.setBookmarkSyncBusy(true)
            playerController.setBookmarkSyncFeedback(null, isError = false)
            val res = app.apiClient.executeBookmarkSync(curBook.id, mode)
            playerController.setBookmarkSyncBusy(false)
            res.onSuccess { r ->
                playerController.updateBookmarkSyncState(r.status)
                playerController.setBookmarkSyncFeedback(r.message, isError = false)
                val shouldApplyAudio = r.movedAudio || (
                    (mode == "furthest" || mode == "ebook") &&
                        r.status?.furthestSource != "audio" &&
                        (playerController.state.value.chapterIndex != r.newChapterIndex ||
                            kotlin.math.abs(playerController.state.value.positionSec - r.newPositionSec) > 3.0 ||
                            curBook.chapters.size <= r.newChapterIndex)
                    )
                if (shouldApplyAudio) {
                    applySyncedAudioToBook(
                        targetBook = curBook,
                        newChapterIndex = r.newChapterIndex,
                        newPositionSec = r.newPositionSec,
                        message = r.message,
                        syncStatus = r.status,
                    )
                } else {
                    refreshReadToMeQueue(silent = true)
                }
                _toastMessage.value = r.message
            }.onFailure { err ->
                val cleanErr = err.message ?: "Bookmark sync failed"
                playerController.setBookmarkSyncFeedback(cleanErr, isError = true)
                refreshBookmarkSyncForBook(curBook.id)
                refreshReadToMeQueue(silent = true)
                _toastMessage.value = cleanErr
            }
        }
    }

    fun revertCurrentBookSync(historyId: Int) {
        val curBook = playerController.state.value.currentBook
        viewModelScope.launch {
            playerController.setBookmarkSyncBusy(true)
            playerController.setBookmarkSyncFeedback(null, isError = false)
            val res = app.apiClient.revertBookmarkSync(historyId)
            playerController.setBookmarkSyncBusy(false)
            res.onSuccess { r ->
                playerController.updateBookmarkSyncState(r.status)
                playerController.setBookmarkSyncFeedback(r.message, isError = false)
                if (r.movedAudio) {
                    if (curBook != null) {
                        applySyncedAudioToBook(
                            targetBook = curBook,
                            newChapterIndex = r.newChapterIndex,
                            newPositionSec = r.newPositionSec,
                            message = r.message,
                            syncStatus = r.status,
                        )
                    } else {
                        playerController.applySyncedAudioPosition(r.newChapterIndex, r.newPositionSec, r.message)
                    }
                }
                _toastMessage.value = r.message
            }.onFailure { err ->
                val cleanErr = err.message ?: "Revert failed"
                playerController.setBookmarkSyncFeedback(cleanErr, isError = true)
                _toastMessage.value = cleanErr
            }
        }
    }

    fun searchEbooksForBookLink(audioItemId: String, query: String) {
        if (audioItemId.isBlank()) return
        viewModelScope.launch {
            _linkSearchLoading.value = true
            val res = app.apiClient.searchEbooksForLink(audioItemId, query)
            _linkSearchLoading.value = false
            res.onSuccess { sr ->
                _linkSearchResults.value = sr
            }.onFailure { err ->
                _toastMessage.value = "Search ebooks failed: ${err.message}"
            }
        }
    }

    private fun applyLinkActionResult(
        audioItemId: String,
        isStandalone: Boolean,
        res: Result<Pair<String, BookmarkSyncStatus?>>,
    ) {
        viewModelScope.launch {
            res.onSuccess { (msg, st) ->
                val cleanStatus = st ?: BookmarkSyncStatus(hasPair = false)
                persistSyncedLinkedEbookLocally(audioItemId, st)
                if (_standaloneSyncBook.value?.id == audioItemId) {
                    _standaloneSyncStatus.value = cleanStatus
                    _standaloneSyncFeedback.value = msg
                    _standaloneSyncFeedbackError.value = false
                }
                if (playerController.state.value.currentBook?.id == audioItemId) {
                    playerController.updateBookmarkSyncState(cleanStatus)
                    playerController.setBookmarkSyncFeedback(msg, isError = false)
                }
                _toastMessage.value = msg
            }.onFailure { err ->
                val cleanErr = err.message ?: "Could not update ebook link"
                if (isStandalone && _standaloneSyncBook.value?.id == audioItemId) {
                    _standaloneSyncFeedback.value = cleanErr
                    _standaloneSyncFeedbackError.value = true
                }
                if (playerController.state.value.currentBook?.id == audioItemId) {
                    playerController.setBookmarkSyncFeedback(cleanErr, isError = true)
                }
                _toastMessage.value = cleanErr
            }
        }
    }

    fun setBookEbookLink(
        audioItemId: String,
        bookItemId: String,
        epubFileId: String,
        epubFileName: String,
        moonPoFile: String,
        isStandalone: Boolean,
    ) {
        if (audioItemId.isBlank() || bookItemId.isBlank()) return
        viewModelScope.launch {
            if (isStandalone) {
                _standaloneSyncBusy.value = true
                _standaloneSyncFeedback.value = null
            } else {
                playerController.setBookmarkSyncBusy(true)
                playerController.setBookmarkSyncFeedback(null, isError = false)
            }
            val res = app.apiClient.setAudiobookEbookLink(
                audioItemId = audioItemId,
                bookItemId = bookItemId,
                epubFileId = epubFileId,
                epubFileName = epubFileName,
                moonPoFile = moonPoFile,
            )
            if (isStandalone) _standaloneSyncBusy.value = false else playerController.setBookmarkSyncBusy(false)
            applyLinkActionResult(audioItemId, isStandalone, res)
        }
    }

    fun deleteBookEbookLink(audioItemId: String, isStandalone: Boolean) {
        if (audioItemId.isBlank()) return
        viewModelScope.launch {
            if (isStandalone) {
                _standaloneSyncBusy.value = true
                _standaloneSyncFeedback.value = null
            } else {
                playerController.setBookmarkSyncBusy(true)
                playerController.setBookmarkSyncFeedback(null, isError = false)
            }
            val res = app.apiClient.deleteAudiobookEbookLink(audioItemId)
            if (isStandalone) _standaloneSyncBusy.value = false else playerController.setBookmarkSyncBusy(false)
            applyLinkActionResult(audioItemId, isStandalone, res)
        }
    }

    fun autoDetectBookEbookLink(audioItemId: String, isStandalone: Boolean) {
        if (audioItemId.isBlank()) return
        viewModelScope.launch {
            if (isStandalone) {
                _standaloneSyncBusy.value = true
                _standaloneSyncFeedback.value = null
            } else {
                playerController.setBookmarkSyncBusy(true)
                playerController.setBookmarkSyncFeedback(null, isError = false)
            }
            val res = app.apiClient.autoDetectAudiobookEbookLink(audioItemId)
            if (isStandalone) _standaloneSyncBusy.value = false else playerController.setBookmarkSyncBusy(false)
            applyLinkActionResult(audioItemId, isStandalone, res)
        }
    }

    override fun onCleared() {
        super.onCleared()
        playerController.persistPosition()
    }
}
