package com.mylibrary.music.ui

import android.app.Application
import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Bundle
import androidx.core.content.ContextCompat
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.ListenableFuture
import com.mylibrary.music.data.MusicAlbum
import com.mylibrary.music.data.MusicApiClient
import com.mylibrary.music.data.MusicAppUpdateInfo
import com.mylibrary.music.data.MusicAppUpdater
import com.mylibrary.music.data.MusicArtist
import com.mylibrary.music.data.MusicDownloadManager
import com.mylibrary.music.data.MusicSettings
import com.mylibrary.music.data.MusicSettingsStore
import com.mylibrary.music.data.MusicSummary
import com.mylibrary.music.data.MusicTrack
import com.mylibrary.music.player.MusicPlaybackService
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

enum class MusicTab {
    SONGS,
    ALBUMS,
    ARTISTS,
    OFFLINE,
    SETTINGS,
}

data class MusicUiState(
    val activeTab: MusicTab = MusicTab.SONGS,
    val isLoading: Boolean = false,
    val errorMessage: String? = null,
    val toastMessage: String? = null,
    val summary: MusicSummary = MusicSummary(),
    val searchQuery: String = "",
    val selectedArtist: String = "",
    val selectedGenre: String = "",
    val sortMode: String = "",
    // Songs tab
    val tracks: List<MusicTrack> = emptyList(),
    val tracksPage: Int = 1,
    val tracksTotal: Int = 0,
    val tracksHasMore: Boolean = false,
    // Albums tab
    val albums: List<MusicAlbum> = emptyList(),
    val albumsPage: Int = 1,
    val albumsTotal: Int = 0,
    val albumsHasMore: Boolean = false,
    // Artists tab
    val artists: List<MusicArtist> = emptyList(),
    val artistsPage: Int = 1,
    val artistsTotal: Int = 0,
    val artistsHasMore: Boolean = false,
    // Opened album detail sheet
    val openAlbum: MusicAlbum? = null,
    val openAlbumTracks: List<MusicTrack> = emptyList(),
    val isAlbumLoading: Boolean = false,
    // Active Queue & Player state
    val queue: List<MusicTrack> = emptyList(),
    val currentQueueIndex: Int = -1,
    val currentTrack: MusicTrack? = null,
    val isPlaying: Boolean = false,
    val positionMs: Long = 0L,
    val durationMs: Long = 0L,
    val shuffleEnabled: Boolean = false,
    val repeatMode: Int = Player.REPEAT_MODE_OFF,
    // Offline downloads
    val offlineTracks: List<MusicTrack> = emptyList(),
    val offlineIds: Set<String> = emptySet(),
    val downloadingIds: Set<String> = emptySet(),
    // Settings & OTA Update
    val settings: MusicSettings = MusicSettings(),
    val updateInfo: MusicAppUpdateInfo? = null,
    val isCheckingUpdate: Boolean = false,
    val isDownloadingUpdate: Boolean = false,
    val updateProgressPct: Int = 0,
)

class MusicViewModel(application: Application) : AndroidViewModel(application) {

    val settingsStore = MusicSettingsStore(application)
    val apiClient = MusicApiClient(settingsStore)
    val downloadManager = MusicDownloadManager(application, settingsStore)
    val appUpdater = MusicAppUpdater(application, settingsStore, apiClient)

    private val _uiState = MutableStateFlow(MusicUiState(settings = settingsStore.current))
    val uiState: StateFlow<MusicUiState> = _uiState.asStateFlow()

    private var controllerFuture: ListenableFuture<MediaController>? = null
    private var controller: MediaController? = null
    private var searchDebounceJob: Job? = null
    private var progressPollJob: Job? = null

    init {
        connectMediaSession(application)
        viewModelScope.launch {
            settingsStore.flow.collect { s ->
                _uiState.update { it.copy(settings = s) }
            }
        }
        viewModelScope.launch {
            downloadManager.offlineTracks.collect { list ->
                _uiState.update { it.copy(offlineTracks = list, offlineIds = list.map { t -> t.id }.toSet()) }
            }
        }
        refreshCurrentTab(resetPage = true)
        checkForUpdate(silent = true)
    }

    private fun connectMediaSession(app: Application) {
        val token = SessionToken(app, ComponentName(app, MusicPlaybackService::class.java))
        val future = MediaController.Builder(app, token).buildAsync()
        controllerFuture = future
        future.addListener(
            {
                runCatching {
                    val mc = future.get()
                    controller = mc
                    mc.addListener(object : Player.Listener {
                        override fun onIsPlayingChanged(isPlaying: Boolean) {
                            syncPlayerState()
                        }

                        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                            syncPlayerState()
                        }

                        override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) {
                            syncPlayerState()
                        }

                        override fun onRepeatModeChanged(repeatMode: Int) {
                            syncPlayerState()
                        }

                        override fun onPlaybackStateChanged(playbackState: Int) {
                            syncPlayerState()
                        }
                    })
                    syncPlayerState()
                    startProgressTicker()
                }
            },
            ContextCompat.getMainExecutor(app),
        )
    }

    private fun startProgressTicker() {
        progressPollJob?.cancel()
        progressPollJob = viewModelScope.launch {
            while (isActive) {
                val mc = controller
                if (mc != null && mc.isPlaying) {
                    _uiState.update {
                        it.copy(
                            positionMs = mc.currentPosition.coerceAtLeast(0L),
                            durationMs = mc.duration.takeIf { d -> d > 0L } ?: it.durationMs,
                        )
                    }
                }
                delay(500L)
            }
        }
    }

    private fun syncPlayerState() {
        val mc = controller ?: return
        val idx = mc.currentMediaItemIndex
        val q = _uiState.value.queue
        val cur = if (idx in q.indices) q[idx] else _uiState.value.currentTrack
        _uiState.update {
            it.copy(
                currentQueueIndex = idx,
                currentTrack = cur,
                isPlaying = mc.isPlaying,
                positionMs = mc.currentPosition.coerceAtLeast(0L),
                durationMs = mc.duration.takeIf { d -> d > 0L }
                    ?: ((cur?.durationSec ?: 0) * 1000L),
                shuffleEnabled = mc.shuffleModeEnabled,
                repeatMode = mc.repeatMode,
            )
        }
    }

    fun clearToast() {
        _uiState.update { it.copy(toastMessage = null) }
    }

    fun selectTab(tab: MusicTab) {
        _uiState.update { it.copy(activeTab = tab, errorMessage = null) }
        when (tab) {
            MusicTab.SONGS -> if (_uiState.value.tracks.isEmpty()) loadTracks(1)
            MusicTab.ALBUMS -> if (_uiState.value.albums.isEmpty()) loadAlbums(1)
            MusicTab.ARTISTS -> if (_uiState.value.artists.isEmpty()) loadArtists(1)
            MusicTab.OFFLINE, MusicTab.SETTINGS -> Unit
        }
    }

    fun updateSearchQuery(q: String) {
        _uiState.update { it.copy(searchQuery = q) }
        searchDebounceJob?.cancel()
        searchDebounceJob = viewModelScope.launch {
            delay(280L)
            refreshCurrentTab(resetPage = true)
        }
    }

    fun filterByArtist(artist: String) {
        _uiState.update { it.copy(selectedArtist = artist, activeTab = MusicTab.SONGS) }
        loadTracks(1)
    }

    fun filterByGenre(genre: String) {
        _uiState.update { it.copy(selectedGenre = genre) }
        if (_uiState.value.activeTab == MusicTab.ARTISTS || _uiState.value.activeTab == MusicTab.SETTINGS) {
            _uiState.update { it.copy(activeTab = MusicTab.SONGS) }
        }
        refreshCurrentTab(resetPage = true)
    }

    fun updateSortMode(sort: String) {
        _uiState.update { it.copy(sortMode = sort) }
        refreshCurrentTab(resetPage = true)
    }

    fun clearAllFilters() {
        _uiState.update { it.copy(searchQuery = "", selectedArtist = "", selectedGenre = "", sortMode = "") }
        refreshCurrentTab(resetPage = true)
    }

    fun refreshCurrentTab(resetPage: Boolean = false) {
        when (_uiState.value.activeTab) {
            MusicTab.SONGS -> loadTracks(if (resetPage) 1 else _uiState.value.tracksPage)
            MusicTab.ALBUMS -> loadAlbums(if (resetPage) 1 else _uiState.value.albumsPage)
            MusicTab.ARTISTS -> loadArtists(if (resetPage) 1 else _uiState.value.artistsPage)
            MusicTab.OFFLINE, MusicTab.SETTINGS -> loadTracks(1)
        }
    }

    fun loadTracks(page: Int) {
        val st = _uiState.value
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, errorMessage = null) }
            apiClient.fetchTracks(
                query = st.searchQuery,
                artist = st.selectedArtist,
                genre = st.selectedGenre,
                sort = st.sortMode,
                page = page,
                perPage = 100,
            ).onSuccess { res ->
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        tracks = if (page == 1) res.items else (it.tracks + res.items).distinctBy { t -> t.id },
                        tracksPage = res.page,
                        tracksTotal = res.total,
                        tracksHasMore = res.hasMore,
                        summary = res.summary ?: it.summary,
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoading = false, errorMessage = err.message) }
            }
        }
    }

    fun loadAlbums(page: Int) {
        val st = _uiState.value
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, errorMessage = null) }
            apiClient.fetchAlbums(
                query = st.searchQuery,
                artist = st.selectedArtist,
                genre = st.selectedGenre,
                sort = st.sortMode,
                page = page,
                perPage = 80,
            ).onSuccess { res ->
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        albums = if (page == 1) res.items else (it.albums + res.items).distinctBy { a -> a.id },
                        albumsPage = res.page,
                        albumsTotal = res.total,
                        albumsHasMore = res.hasMore,
                        summary = res.summary ?: it.summary,
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoading = false, errorMessage = err.message) }
            }
        }
    }

    fun loadArtists(page: Int) {
        val st = _uiState.value
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, errorMessage = null) }
            apiClient.fetchArtists(
                query = st.searchQuery,
                page = page,
                perPage = 120,
            ).onSuccess { res ->
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        artists = if (page == 1) res.items else (it.artists + res.items).distinctBy { a -> a.name },
                        artistsPage = res.page,
                        artistsTotal = res.total,
                        artistsHasMore = res.hasMore,
                        summary = res.summary ?: it.summary,
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoading = false, errorMessage = err.message) }
            }
        }
    }

    fun openAlbumDetail(album: MusicAlbum) {
        _uiState.update { it.copy(openAlbum = album, openAlbumTracks = emptyList(), isAlbumLoading = true) }
        viewModelScope.launch {
            apiClient.fetchAlbumDetail(album.id).onSuccess { (alb, tracks) ->
                _uiState.update { it.copy(openAlbum = alb, openAlbumTracks = tracks, isAlbumLoading = false) }
            }.onFailure { err ->
                _uiState.update { it.copy(isAlbumLoading = false, toastMessage = "Failed to load album: ${err.message}") }
            }
        }
    }

    fun closeAlbumDetail() {
        _uiState.update { it.copy(openAlbum = null, openAlbumTracks = emptyList()) }
    }

    private fun buildMediaItem(track: MusicTrack): MediaItem {
        val playableUri = downloadManager.resolvePlayableUri(track)
        val metaBuilder = MediaMetadata.Builder()
            .setTitle(track.title)
            .setArtist(track.artist)
            .setAlbumTitle(track.album)
            .setGenre(track.genre)
        if (track.trackNum > 0) metaBuilder.setTrackNumber(track.trackNum)
        if (track.coverUrl.isNotBlank()) {
            runCatching { metaBuilder.setArtworkUri(Uri.parse(track.coverUrl)) }
        }
        return MediaItem.Builder()
            .setMediaId(track.id)
            .setUri(playableUri)
            .setMediaMetadata(metaBuilder.build())
            .setTag(track)
            .build()
    }

    fun playTrackList(list: List<MusicTrack>, startIndex: Int = 0, shuffle: Boolean = false) {
        if (list.isEmpty()) return
        val mc = controller ?: run {
            _uiState.update { it.copy(toastMessage = "Initializing audio engine…") }
            return
        }
        val safeStart = startIndex.coerceIn(0, list.lastIndex)
        _uiState.update {
            it.copy(
                queue = list,
                currentQueueIndex = safeStart,
                currentTrack = list[safeStart],
                shuffleEnabled = shuffle,
            )
        }
        val mediaItems = list.map(::buildMediaItem)
        mc.shuffleModeEnabled = shuffle
        mc.setMediaItems(mediaItems, safeStart, 0L)
        mc.prepare()
        mc.play()
    }

    fun enqueueTrack(track: MusicTrack) {
        val mc = controller ?: return
        val curQ = _uiState.value.queue
        if (curQ.isEmpty()) {
            playTrackList(listOf(track), 0)
            return
        }
        val nextQ = curQ + track
        _uiState.update { it.copy(queue = nextQ, toastMessage = "Added \"${track.title}\" to Up Next") }
        mc.addMediaItem(buildMediaItem(track))
    }

    fun playAlbumById(albumId: String, shuffle: Boolean = false) {
        viewModelScope.launch {
            apiClient.fetchAlbumDetail(albumId).onSuccess { (_, tracks) ->
                val list = if (shuffle) tracks.shuffled() else tracks
                playTrackList(list, startIndex = 0, shuffle = shuffle)
            }.onFailure { err ->
                _uiState.update { it.copy(toastMessage = "Album load error: ${err.message}") }
            }
        }
    }

    fun shuffleAll() {
        val st = _uiState.value
        if (st.activeTab == MusicTab.OFFLINE && st.offlineTracks.isNotEmpty()) {
            playTrackList(st.offlineTracks.shuffled(), 0, shuffle = true)
            return
        }
        viewModelScope.launch {
            apiClient.fetchTracks(
                query = st.searchQuery,
                artist = st.selectedArtist,
                genre = st.selectedGenre,
                sort = "random",
                page = 1,
                perPage = 250,
            ).onSuccess { res ->
                if (res.items.isNotEmpty()) {
                    playTrackList(res.items, startIndex = 0, shuffle = true)
                    _uiState.update { it.copy(toastMessage = "Shuffling ${res.items.size} songs!") }
                }
            }.onFailure {
                if (st.offlineTracks.isNotEmpty()) {
                    playTrackList(st.offlineTracks.shuffled(), 0, shuffle = true)
                } else {
                    _uiState.update { s -> s.copy(toastMessage = "Could not reach server to shuffle.") }
                }
            }
        }
    }

    fun togglePlayPause() {
        val mc = controller ?: return
        if (mc.mediaItemCount == 0) {
            val st = _uiState.value
            when {
                st.tracks.isNotEmpty() -> playTrackList(st.tracks, 0)
                st.offlineTracks.isNotEmpty() -> playTrackList(st.offlineTracks, 0)
                else -> shuffleAll()
            }
            return
        }
        if (mc.isPlaying) mc.pause() else mc.play()
    }

    fun skipNext() {
        controller?.seekToNextMediaItem()
    }

    fun skipPrev() {
        val mc = controller ?: return
        if (mc.currentPosition > 4000L) {
            mc.seekTo(0L)
        } else {
            mc.seekToPreviousMediaItem()
        }
    }

    fun seekToMs(ms: Long) {
        val mc = controller ?: return
        mc.seekTo(ms.coerceAtLeast(0L))
        _uiState.update { it.copy(positionMs = ms.coerceAtLeast(0L)) }
    }

    fun jumpToQueueIndex(idx: Int) {
        val mc = controller ?: return
        if (idx in 0 until mc.mediaItemCount) {
            mc.seekTo(idx, 0L)
            mc.play()
        }
    }

    fun toggleShuffle() {
        val mc = controller ?: return
        mc.shuffleModeEnabled = !mc.shuffleModeEnabled
        syncPlayerState()
    }

    fun cycleRepeatMode() {
        val mc = controller ?: return
        mc.repeatMode = when (mc.repeatMode) {
            Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
            Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
            else -> Player.REPEAT_MODE_OFF
        }
        syncPlayerState()
    }

    fun toggleOfflineTrack(track: MusicTrack) {
        if (track.id in _uiState.value.offlineIds) {
            viewModelScope.launch {
                downloadManager.removeOfflineTrack(track.id)
                _uiState.update { it.copy(toastMessage = "Removed offline copy of \"${track.title}\"") }
            }
            return
        }
        if (track.id in _uiState.value.downloadingIds) return
        viewModelScope.launch {
            _uiState.update { it.copy(downloadingIds = it.downloadingIds + track.id) }
            downloadManager.downloadTrack(track)
                .onSuccess {
                    _uiState.update {
                        it.copy(
                            downloadingIds = it.downloadingIds - track.id,
                            toastMessage = "Saved \"${track.title}\" for offline play",
                        )
                    }
                }
                .onFailure { err ->
                    _uiState.update {
                        it.copy(
                            downloadingIds = it.downloadingIds - track.id,
                            toastMessage = "Download failed: ${err.message}",
                        )
                    }
                }
        }
    }

    fun downloadEntireAlbumOffline(albumId: String) {
        viewModelScope.launch {
            apiClient.fetchAlbumDetail(albumId).onSuccess { (alb, tracks) ->
                _uiState.update { it.copy(toastMessage = "Downloading ${tracks.size} tracks from \"${alb.title}\"…") }
                var okCount = 0
                for (tr in tracks) {
                    _uiState.update { it.copy(downloadingIds = it.downloadingIds + tr.id) }
                    if (downloadManager.downloadTrack(tr).isSuccess) okCount++
                    _uiState.update { it.copy(downloadingIds = it.downloadingIds - tr.id) }
                }
                _uiState.update { it.copy(toastMessage = "Saved $okCount/${tracks.size} tracks offline!") }
            }
        }
    }

    fun clearAllOfflineDownloads() {
        viewModelScope.launch {
            downloadManager.clearAllOffline()
            _uiState.update { it.copy(toastMessage = "Cleared all offline music downloads.") }
        }
    }

    fun promoteAlbumToAudiobooks(album: MusicAlbum) {
        viewModelScope.launch {
            apiClient.promoteAlbumToAudiobooks(album.id).onSuccess { msg ->
                _uiState.update {
                    it.copy(
                        openAlbum = if (it.openAlbum?.id == album.id) null else it.openAlbum,
                        albums = it.albums.filterNot { a -> a.id == album.id },
                        toastMessage = msg,
                    )
                }
                loadTracks(1)
            }.onFailure { err ->
                _uiState.update { it.copy(toastMessage = "Move failed: ${err.message}") }
            }
        }
    }

    fun rescanServerLibrary() {
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true) }
            apiClient.rescanServer().onSuccess { sum ->
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        summary = sum ?: it.summary,
                        toastMessage = "Rescanned NAS MP3 catalog!",
                    )
                }
                refreshCurrentTab(resetPage = true)
            }.onFailure { err ->
                _uiState.update { it.copy(isLoading = false, toastMessage = "Rescan error: ${err.message}") }
            }
        }
    }

    fun saveSettings(updated: MusicSettings) {
        settingsStore.save(updated)
        _uiState.update { it.copy(toastMessage = "Saved MyLibrary Music settings!") }
        refreshCurrentTab(resetPage = true)
    }

    fun checkForUpdate(silent: Boolean = false) {
        viewModelScope.launch {
            if (!silent) _uiState.update { it.copy(isCheckingUpdate = true) }
            appUpdater.checkForUpdate().onSuccess { info ->
                _uiState.update {
                    it.copy(
                        isCheckingUpdate = false,
                        updateInfo = info,
                        toastMessage = when {
                            silent -> it.toastMessage
                            info == null -> "No update metadata published yet."
                            info.isNewerThanInstalled -> "Update v${info.versionName} available!"
                            else -> "MyLibrary Music is up to date (v${info.versionName})."
                        },
                    )
                }
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isCheckingUpdate = false,
                        toastMessage = if (silent) it.toastMessage else "Update check failed: ${err.message}",
                    )
                }
            }
        }
    }

    fun downloadAndInstallUpdate(activityContext: Context) {
        val info = _uiState.value.updateInfo ?: return
        if (!appUpdater.canInstallPackages()) {
            appUpdater.openInstallPermissionSettings(activityContext)
            _uiState.update { it.copy(toastMessage = "Allow installs from this source, then tap Install Update again.") }
            return
        }
        viewModelScope.launch {
            _uiState.update { it.copy(isDownloadingUpdate = true, updateProgressPct = 0) }
            appUpdater.downloadApk(info) { done, total ->
                val pct = if (total > 0L) ((done * 100L) / total).toInt().coerceIn(0, 100) else 50
                _uiState.update { it.copy(updateProgressPct = pct) }
            }.onSuccess { apkFile ->
                _uiState.update { it.copy(isDownloadingUpdate = false, updateProgressPct = 100) }
                appUpdater.launchInstaller(activityContext, apkFile)
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isDownloadingUpdate = false,
                        toastMessage = "APK download failed: ${err.message}",
                    )
                }
            }
        }
    }

    override fun onCleared() {
        progressPollJob?.cancel()
        controllerFuture?.let { MediaController.releaseFuture(it) }
        controller = null
        super.onCleared()
    }
}
