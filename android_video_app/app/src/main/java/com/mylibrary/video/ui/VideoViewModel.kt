package com.mylibrary.video.ui

import android.app.Application
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import androidx.core.content.FileProvider
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.mylibrary.video.data.CompanionPdf
import com.mylibrary.video.data.CourseDownloadProgress
import com.mylibrary.video.data.HiddenPhoneVideo
import com.mylibrary.video.data.VideoApiClient
import com.mylibrary.video.data.VideoAppSettings
import com.mylibrary.video.data.VideoAppUpdateInfo
import com.mylibrary.video.data.VideoAppUpdater
import com.mylibrary.video.data.VideoBookmarkPin
import com.mylibrary.video.data.VideoBookmarkRepository
import com.mylibrary.video.data.VideoBookmarkState
import com.mylibrary.video.data.VideoCourseDetail
import com.mylibrary.video.data.VideoCourseSummary
import com.mylibrary.video.data.VideoDownloader
import com.mylibrary.video.data.VideoShelvesSummary
import com.mylibrary.video.data.VideoSettingsStore
import com.mylibrary.video.player.PlayerPlaybackState
import com.mylibrary.video.player.VideoPlayerController
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File

enum class VideoNavTab { COURSES, PLAYER, DOWNLOADS, SETTINGS }

data class VideoUiState(
    val activeTab: VideoNavTab = VideoNavTab.COURSES,
    val isLoading: Boolean = false,
    val isCourseLoading: Boolean = false,
    val isOfflineMode: Boolean = false,
    val errorMessage: String? = null,
    val toastMessage: String? = null,
    val searchQuery: String = "",
    val activeFilter: String = "all", // all | in_progress | completed | interesting | offline
    val activeTag: String = "",
    val sortMode: String = "recent",
    val courses: List<VideoCourseSummary> = emptyList(),
    val offlineCourses: List<VideoCourseSummary> = emptyList(),
    val shelves: VideoShelvesSummary = VideoShelvesSummary(),
    val currentCourse: VideoCourseDetail? = null,
    val isFullscreen: Boolean = false,
    val updateInfo: VideoAppUpdateInfo? = null,
    val showUpdateDialog: Boolean = false,
    val updateDownloadProgress: Float? = null,
    val updateStatusText: String = "",
    val isDownloadingUpdate: Boolean = false,
    val downloadedApkFile: File? = null,
)

class VideoViewModel(app: Application) : AndroidViewModel(app) {
    val settingsStore = VideoSettingsStore(app)
    val apiClient = VideoApiClient(settingsStore)
    val bookmarkRepo = VideoBookmarkRepository(app, apiClient)
    val downloader = VideoDownloader(app, apiClient)
    val updater = VideoAppUpdater(app, settingsStore, apiClient)

    val playerController = VideoPlayerController(
        context = app,
        apiClient = apiClient,
        onProgressPersist = { lessonIdx, posSec, durSec, speed, completed ->
            persistActivePlayback(lessonIdx, posSec, durSec, speed, completed)
        },
        onAutoAdvanceRequested = { nextIdx ->
            if (settingsStore.current.autoAdvanceNextLesson) {
                jumpToLesson(nextIdx, startSec = 0.0, autoPlay = true)
            }
        },
    )

    private val _ui = MutableStateFlow(VideoUiState())
    val ui: StateFlow<VideoUiState> = _ui.asStateFlow()

    val settings: StateFlow<VideoAppSettings> = settingsStore.settings
    val playbackState: StateFlow<PlayerPlaybackState> = playerController.state
    val activeDownloads: StateFlow<Map<String, CourseDownloadProgress>> = downloader.activeDownloads

    private var connectivityManager: ConnectivityManager? = null
    private val netCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            if (settingsStore.current.autoSyncOnReconnect) {
                viewModelScope.launch {
                    bookmarkRepo.flushAllDirty()
                }
            }
        }
    }

    init {
        runCatching {
            val cm = app.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            connectivityManager = cm
            cm?.registerDefaultNetworkCallback(netCallback)
        }
        viewModelScope.launch {
            downloader.downloadVersion.collect {
                refreshOfflineAnnotations()
            }
        }
        refreshCatalog(forceRefresh = false)
        if (settingsStore.current.autoCheckUpdates) {
            checkForAppUpdate(silent = true)
        }
    }

    fun selectTab(tab: VideoNavTab) {
        _ui.value = _ui.value.copy(activeTab = tab, isFullscreen = false)
    }

    fun setFullscreen(fullscreen: Boolean) {
        _ui.value = _ui.value.copy(isFullscreen = fullscreen)
    }

    fun clearToast() {
        _ui.value = _ui.value.copy(toastMessage = null)
    }

    fun setSearchQuery(q: String) {
        _ui.value = _ui.value.copy(searchQuery = q)
        refreshCatalog(forceRefresh = false)
    }

    fun setFilter(filter: String) {
        _ui.value = _ui.value.copy(activeFilter = filter)
        if (filter == "offline") {
            refreshOfflineAnnotations()
        } else {
            refreshCatalog(forceRefresh = false)
        }
    }

    fun setTagFilter(tag: String) {
        val nextTag = if (_ui.value.activeTag == tag) "" else tag
        _ui.value = _ui.value.copy(activeTag = nextTag)
        refreshCatalog(forceRefresh = false)
    }

    fun setSortMode(sort: String) {
        _ui.value = _ui.value.copy(sortMode = sort)
        refreshCatalog(forceRefresh = false)
    }

    fun refreshCatalog(forceRefresh: Boolean = false) {
        viewModelScope.launch {
            val cur = _ui.value
            _ui.value = cur.copy(isLoading = true, errorMessage = null)
            bookmarkRepo.flushAllDirty()

            val offlineList = downloader.listAllOfflineCourseSummaries(bookmarkRepo)
                .filterNot { settingsStore.current.isVideoHidden(it.id, it.webdavKey) }

            if (cur.activeFilter == "offline") {
                _ui.value = _ui.value.copy(
                    isLoading = false,
                    courses = offlineList,
                    offlineCourses = offlineList,
                )
                return@launch
            }

            val res = apiClient.fetchCourses(
                query = cur.searchQuery,
                sort = cur.sortMode,
                tag = cur.activeTag,
                onlyInProgress = cur.activeFilter == "in_progress",
                onlyCompleted = cur.activeFilter == "completed",
                onlyInteresting = cur.activeFilter == "interesting",
                forceRefresh = forceRefresh,
            )

            res.onSuccess { page ->
                val enriched = page.items
                    .filterNot { settingsStore.current.isVideoHidden(it.id, it.webdavKey) }
                    .map { item -> overlayLocalStateOntoSummary(item) }
                _ui.value = _ui.value.copy(
                    isLoading = false,
                    isOfflineMode = false,
                    errorMessage = null,
                    courses = enriched,
                    offlineCourses = offlineList,
                    shelves = page.shelves,
                )
            }.onFailure { err ->
                _ui.value = _ui.value.copy(
                    isLoading = false,
                    isOfflineMode = true,
                    courses = offlineList,
                    offlineCourses = offlineList,
                    errorMessage = if (offlineList.isNotEmpty()) {
                        "Offline mode — showing ${offlineList.size} downloaded course(s)"
                    } else {
                        "Could not connect to MyLibrary (${err.message ?: "offline"})"
                    },
                )
            }
        }
    }

    fun syncNasVideosOnServer() {
        viewModelScope.launch {
            _ui.value = _ui.value.copy(toastMessage = "Scanning NAS /videos…")
            val res = apiClient.postVideoAction(
                JSONObject().apply {
                    put("action", "sync_videos")
                    put("force_refresh", true)
                }
            )
            res.onSuccess { obj ->
                val active = obj.optInt("active_videos", 0)
                val created = obj.optInt("created", 0)
                _ui.value = _ui.value.copy(toastMessage = "Synced $active video courses ($created new)")
                refreshCatalog(forceRefresh = true)
            }.onFailure { e ->
                _ui.value = _ui.value.copy(toastMessage = "Sync failed: ${e.message}")
            }
        }
    }

    /**
     * Opens a course in the Player tab paused at the latest synced bookmark position
     * (never auto-starts playback unless the user taps an explicit Play button).
     */
    fun openCourse(courseId: String, switchToPlayerTab: Boolean = true) {
        viewModelScope.launch {
            _ui.value = _ui.value.copy(
                isCourseLoading = true,
                activeTab = if (switchToPlayerTab) VideoNavTab.PLAYER else _ui.value.activeTab,
            )
            // Persist any previous course position first
            playerController.persistNow(completed = false)
            playerController.pause()

            val detailRes = apiClient.fetchCourseDetail(courseId)
            val detail = detailRes.getOrElse {
                downloader.loadOfflineCourseDetail(courseId, bookmarkRepo)
            }

            if (detail == null) {
                _ui.value = _ui.value.copy(
                    isCourseLoading = false,
                    toastMessage = "Unable to load course (offline and not downloaded yet).",
                )
                return@launch
            }

            val mergedBm = bookmarkRepo.syncWithRemote(detail.itemId, detail.webdavKey, detail.bookmarkState)
            val withOffline = applyBookmarkStateToDetail(downloader.attachOfflinePaths(detail), mergedBm)
            downloader.saveOfflineManifest(withOffline)

            val startLesson = mergedBm.lessonIndex.coerceIn(0, (withOffline.lessons.size - 1).coerceAtLeast(0))
            playerController.loadCourseLesson(
                course = withOffline,
                lessonIndex = startLesson,
                startPositionSec = mergedBm.positionSec,
                playbackSpeed = mergedBm.playbackRate,
                autoPlay = false, // Explicit Play-only behavior
            )

            _ui.value = _ui.value.copy(
                isCourseLoading = false,
                currentCourse = withOffline,
            )
        }
    }

    fun jumpToLesson(lessonIndex: Int, startSec: Double = 0.0, autoPlay: Boolean = false) {
        val course = _ui.value.currentCourse ?: return
        if (course.lessons.isEmpty()) return
        playerController.persistNow(completed = false)
        val safeIdx = lessonIndex.coerceIn(0, course.lessons.lastIndex)
        playerController.loadCourseLesson(
            course = course,
            lessonIndex = safeIdx,
            startPositionSec = startSec,
            playbackSpeed = playerController.state.value.playbackSpeed,
            autoPlay = autoPlay,
        )
    }

    fun prevLesson() {
        val posMs = playerController.state.value.positionMs
        if (posMs > 10_000L) {
            playerController.seekToMs(0L)
            return
        }
        val curIdx = playerController.state.value.activeLessonIndex
        if (curIdx > 0) {
            jumpToLesson(curIdx - 1, startSec = 0.0, autoPlay = false)
        }
    }

    fun nextLesson() {
        val course = _ui.value.currentCourse ?: return
        val curIdx = playerController.state.value.activeLessonIndex
        if (curIdx + 1 < course.lessons.size) {
            jumpToLesson(curIdx + 1, startSec = 0.0, autoPlay = false)
        }
    }

    fun jumpToBookmarkPin(pin: VideoBookmarkPin) {
        jumpToLesson(pin.lessonIndex, startSec = pin.positionSec, autoPlay = false)
        _ui.value = _ui.value.copy(toastMessage = "Jumped to L${pin.lessonNumber} • ${pin.formattedPosition} (tap Play)")
    }

    fun toggleLessonCompleted(lessonIndex: Int) {
        val course = _ui.value.currentCourse ?: return
        viewModelScope.launch {
            val newBm = bookmarkRepo.toggleLessonCompleted(course, lessonIndex)
            val updated = applyBookmarkStateToDetail(course, newBm)
            _ui.value = _ui.value.copy(currentCourse = updated)
            updateCourseInSummaryList(updated)
        }
    }

    fun saveBookmarkPin(label: String, note: String, editingPinId: String? = null) {
        val course = _ui.value.currentCourse ?: return
        val pState = playerController.state.value
        val lIdx = pState.activeLessonIndex.coerceIn(0, (course.lessons.size - 1).coerceAtLeast(0))
        val lesson = course.lessons.getOrNull(lIdx)
        val posSec = pState.positionMs.toDouble() / 1000.0

        viewModelScope.launch {
            val newBm = bookmarkRepo.addOrUpdateBookmarkPin(
                detail = course,
                lessonIndex = lIdx,
                lessonTitle = lesson?.title ?: "Lesson ${lIdx + 1}",
                sectionTitle = lesson?.sectionTitle ?: "",
                positionSec = posSec,
                label = label,
                note = note,
                editingPinId = editingPinId,
            )
            val updated = applyBookmarkStateToDetail(course, newBm)
            _ui.value = _ui.value.copy(
                currentCourse = updated,
                toastMessage = if (editingPinId != null) "Bookmark updated" else "Bookmarked at ${com.mylibrary.video.data.formatHms(posSec)}",
            )
            updateCourseInSummaryList(updated)
        }
    }

    fun deleteBookmarkPin(pinId: String) {
        val course = _ui.value.currentCourse ?: return
        viewModelScope.launch {
            val newBm = bookmarkRepo.deleteBookmarkPin(course, pinId)
            val updated = applyBookmarkStateToDetail(course, newBm)
            _ui.value = _ui.value.copy(currentCourse = updated, toastMessage = "Bookmark removed")
            updateCourseInSummaryList(updated)
        }
    }

    fun toggleCourseInteresting(courseId: String) {
        viewModelScope.launch {
            val res = apiClient.postVideoAction(
                JSONObject().apply {
                    put("action", "toggle_interesting")
                    put("item_id", courseId)
                }
            )
            res.onSuccess { obj ->
                val nextInt = obj.optBoolean("is_interesting", false)
                _ui.value = _ui.value.copy(
                    courses = _ui.value.courses.map { if (it.id == courseId) it.copy(isInteresting = nextInt) else it },
                    currentCourse = _ui.value.currentCourse?.let {
                        if (it.itemId == courseId) it.copy(isInteresting = nextInt) else it
                    },
                )
            }
        }
    }

    fun downloadFullCourse(courseId: String) {
        viewModelScope.launch {
            val detail = if (_ui.value.currentCourse?.itemId == courseId) {
                _ui.value.currentCourse
            } else {
                apiClient.fetchCourseDetail(courseId).getOrNull()
            }
            if (detail == null) {
                _ui.value = _ui.value.copy(toastMessage = "Cannot start download while server is unreachable")
                return@launch
            }
            downloader.enqueueCourseDownload(detail, onlyLessonIndex = null)
            _ui.value = _ui.value.copy(toastMessage = "Downloading ${detail.lessonsCount} lesson(s) for offline viewing…")
        }
    }

    fun downloadSingleLesson(lessonIndex: Int) {
        val detail = _ui.value.currentCourse ?: return
        downloader.enqueueCourseDownload(detail, onlyLessonIndex = lessonIndex)
        _ui.value = _ui.value.copy(toastMessage = "Downloading Lesson ${lessonIndex + 1}…")
    }

    fun deleteOfflineLesson(lessonIndex: Int, fileName: String) {
        val detail = _ui.value.currentCourse ?: return
        downloader.deleteSingleOfflineLesson(detail.itemId, lessonIndex, fileName)
        _ui.value = _ui.value.copy(toastMessage = "Removed offline copy of Lesson ${lessonIndex + 1}")
    }

    fun deleteOfflineCourseFiles(courseId: String) {
        downloader.deleteOfflineCourse(courseId)
        _ui.value = _ui.value.copy(toastMessage = "Offline video files deleted from phone")
    }

    fun removeCourseFromThisPhone(course: VideoCourseSummary) {
        playerController.closeIfMatching(course.id)
        downloader.deleteOfflineCourse(course.id)
        bookmarkRepo.deleteLocalOnly(course.id, course.webdavKey)
        settingsStore.hideVideoOnPhone(course)
        val nextCurrent = _ui.value.currentCourse?.takeIf { it.itemId != course.id }
        _ui.value = _ui.value.copy(
            courses = _ui.value.courses.filterNot { it.id == course.id },
            offlineCourses = _ui.value.offlineCourses.filterNot { it.id == course.id },
            currentCourse = nextCurrent,
            toastMessage = "Removed \"${course.title}\" from this phone (server untouched)",
        )
    }

    fun restoreHiddenVideo(entry: HiddenPhoneVideo) {
        settingsStore.restoreHiddenVideo(entry)
        refreshCatalog(forceRefresh = false)
    }

    fun restoreAllHiddenVideos() {
        settingsStore.restoreAllHiddenVideos()
        refreshCatalog(forceRefresh = false)
    }

    fun openCompanionPdf(activityContext: Context, pdf: CompanionPdf) {
        val course = _ui.value.currentCourse ?: return
        viewModelScope.launch {
            _ui.value = _ui.value.copy(toastMessage = "Opening ${pdf.fileName}…")
            val res = downloader.downloadCompanionPdfNow(course.itemId, pdf)
            res.onSuccess { file ->
                runCatching {
                    val uri = FileProvider.getUriForFile(
                        activityContext,
                        "${activityContext.packageName}.fileprovider",
                        file,
                    )
                    val intent = Intent(Intent.ACTION_VIEW).apply {
                        setDataAndType(uri, "application/pdf")
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    activityContext.startActivity(intent)
                }.onFailure {
                    _ui.value = _ui.value.copy(toastMessage = "No PDF reader app installed on phone")
                }
            }.onFailure { e ->
                _ui.value = _ui.value.copy(toastMessage = "PDF download failed: ${e.message}")
            }
        }
    }

    fun dismissUpdateDialog() {
        _ui.value = _ui.value.copy(showUpdateDialog = false)
    }

    fun checkForAppUpdate(silent: Boolean = false) {
        viewModelScope.launch {
            if (!silent) {
                _ui.value = _ui.value.copy(updateStatusText = "Checking for updates…")
            }
            val res = updater.checkForUpdate()
            res.onSuccess { info ->
                if (info != null && info.isNewerThanInstalled) {
                    _ui.value = _ui.value.copy(
                        updateInfo = info,
                        showUpdateDialog = true,
                        updateStatusText = "Update available: v${info.versionName} (build ${info.versionCode})",
                    )
                } else if (!silent) {
                    _ui.value = _ui.value.copy(
                        updateInfo = info,
                        showUpdateDialog = false,
                        updateStatusText = "Up to date (installed v${com.mylibrary.video.BuildConfig.VERSION_NAME})",
                    )
                }
            }.onFailure { e ->
                if (!silent) {
                    _ui.value = _ui.value.copy(updateStatusText = "Update check failed: ${e.message}")
                }
            }
        }
    }

    fun downloadAndInstallUpdate(activityContext: Context) {
        val info = _ui.value.updateInfo ?: return
        if (!updater.canInstallPackages()) {
            updater.openInstallPermissionSettings(activityContext)
            _ui.value = _ui.value.copy(toastMessage = "Grant 'Install unknown apps' permission, then tap Download & Install again")
            return
        }
        viewModelScope.launch {
            _ui.value = _ui.value.copy(
                isDownloadingUpdate = true,
                updateDownloadProgress = 0f,
                updateStatusText = "Downloading v${info.versionName}…",
            )
            val res = updater.downloadApk(info) { dl, tot ->
                val frac = if (tot > 0L) (dl.toFloat() / tot.toFloat()).coerceIn(0f, 1f) else 0f
                val pct = (frac * 100f).toInt()
                _ui.value = _ui.value.copy(
                    updateDownloadProgress = frac,
                    updateStatusText = "Downloading APK… $pct%",
                )
            }
            res.onSuccess { apkFile ->
                _ui.value = _ui.value.copy(
                    isDownloadingUpdate = false,
                    updateDownloadProgress = null,
                    showUpdateDialog = false,
                    downloadedApkFile = apkFile,
                    updateStatusText = "Ready to install v${info.versionName}",
                )
                updater.launchInstaller(activityContext, apkFile)
            }.onFailure { e ->
                _ui.value = _ui.value.copy(
                    isDownloadingUpdate = false,
                    updateDownloadProgress = null,
                    updateStatusText = "Download failed: ${e.message}",
                )
            }
        }
    }

    private fun persistActivePlayback(
        lessonIndex: Int,
        posSec: Double,
        durSec: Double,
        speed: Float,
        completed: Boolean,
    ) {
        val course = _ui.value.currentCourse ?: return
        val lesson = course.lessons.getOrNull(lessonIndex)
        viewModelScope.launch {
            val saved = bookmarkRepo.savePosition(
                itemId = course.itemId,
                webdavKey = course.webdavKey,
                title = course.title,
                filePath = course.filePath,
                lessonIndex = lessonIndex,
                lessonTitle = lesson?.title ?: "Lesson ${lessonIndex + 1}",
                sectionTitle = lesson?.sectionTitle ?: "",
                positionSec = posSec,
                lessonDurationSec = durSec,
                lessonsCount = course.lessonsCount,
                playbackRate = speed,
                markCompleted = completed,
            )
            val updated = applyBookmarkStateToDetail(course, saved)
            _ui.value = _ui.value.copy(currentCourse = updated)
            updateCourseInSummaryList(updated)
        }
    }

    private fun applyBookmarkStateToDetail(detail: VideoCourseDetail, bm: VideoBookmarkState): VideoCourseDetail {
        val compSet = bm.completedLessons.toSet()
        return detail.copy(
            bookmarkState = bm,
            lessons = detail.lessons.map { l -> l.copy(isCompleted = l.index in compSet) },
        )
    }

    private fun overlayLocalStateOntoSummary(item: VideoCourseSummary): VideoCourseSummary {
        val localBm = bookmarkRepo.readLocal(item.id, item.webdavKey)
        val offlineCnt = downloader.countOfflineLessons(item.id)
        if (localBm == null || localBm.updatedEpoch <= item.updatedEpoch) {
            return item.copy(offlineLessonsCount = offlineCnt)
        }
        return item.copy(
            progressPct = localBm.progressPct,
            lessonIndex = localBm.lessonIndex,
            lessonTitle = localBm.lessonTitle,
            positionSec = localBm.positionSec,
            completedLessonsCount = localBm.completedLessons.size,
            bookmarksCount = localBm.bookmarks.size,
            updatedEpoch = localBm.updatedEpoch,
            offlineLessonsCount = offlineCnt,
        )
    }

    private fun updateCourseInSummaryList(detail: VideoCourseDetail) {
        val bm = detail.bookmarkState
        val offlineCnt = downloader.countOfflineLessons(detail.itemId)
        _ui.value = _ui.value.copy(
            courses = _ui.value.courses.map { c ->
                if (c.id == detail.itemId) {
                    c.copy(
                        progressPct = bm.progressPct,
                        lessonIndex = bm.lessonIndex,
                        lessonTitle = bm.lessonTitle,
                        positionSec = bm.positionSec,
                        completedLessonsCount = bm.completedLessons.size,
                        bookmarksCount = bm.bookmarks.size,
                        updatedEpoch = bm.updatedEpoch,
                        offlineLessonsCount = offlineCnt,
                    )
                } else c
            }
        )
    }

    private fun refreshOfflineAnnotations() {
        val curCourse = _ui.value.currentCourse?.let { downloader.attachOfflinePaths(it) }
        val offList = downloader.listAllOfflineCourseSummaries(bookmarkRepo)
            .filterNot { settingsStore.current.isVideoHidden(it.id, it.webdavKey) }
        _ui.value = _ui.value.copy(
            currentCourse = curCourse,
            offlineCourses = offList,
            courses = if (_ui.value.activeFilter == "offline") {
                offList
            } else {
                _ui.value.courses.map { c -> c.copy(offlineLessonsCount = downloader.countOfflineLessons(c.id)) }
            },
        )
    }

    override fun onCleared() {
        runCatching { connectivityManager?.unregisterNetworkCallback(netCallback) }
        playerController.release()
        super.onCleared()
    }
}
