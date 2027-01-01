package com.mylibrary.audiobook.player

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionToken
import com.mylibrary.audiobook.data.Audiobook
import com.mylibrary.audiobook.data.AudiobookDownloader
import com.mylibrary.audiobook.data.AudiobookSource
import com.mylibrary.audiobook.data.BookmarkPin
import com.mylibrary.audiobook.data.BookmarkRepository
import com.mylibrary.audiobook.data.BookmarkSyncStatus
import com.mylibrary.audiobook.data.MyLibraryApiClient
import com.mylibrary.audiobook.data.SceneIllustration
import com.mylibrary.audiobook.data.SettingsStore
import com.mylibrary.audiobook.data.SleepTimerMode
import com.mylibrary.audiobook.data.SleepTimerState
import com.mylibrary.audiobook.data.formatHms
import com.mylibrary.audiobook.widget.AudiobookWidgetProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.guava.await
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.abs
import kotlin.math.ceil

data class JumpUndoSnapshot(
    val chapterIndex: Int,
    val chapterTitle: String,
    val positionSec: Double,
    val createdAtMs: Long = System.currentTimeMillis(),
)

data class PlayerUiState(
    val currentBook: Audiobook? = null,
    val chapterIndex: Int = 0,
    val chapterTitle: String = "",
    val positionSec: Double = 0.0,
    val chapterDurationSec: Double = 0.0,
    val totalElapsedSec: Double = 0.0,
    val totalDurationSec: Double = 0.0,
    val overallProgressPct: Double = 0.0,
    val isPlaying: Boolean = false,
    val isBuffering: Boolean = false,
    val isAtEndOfBook: Boolean = false,
    val playbackRate: Float = 1.0f,
    val volumeBoostDb: Int = 0,
    val skipSilence: Boolean = false,
    val chapterPauseSeconds: Int = 5,
    val chapterPauseRemainingSec: Int = 0,
    val bookmarks: List<BookmarkPin> = emptyList(),
    val sleepTimer: SleepTimerState = SleepTimerState(),
    val undoJump: JumpUndoSnapshot? = null,
    val saveStatusText: String = "Auto-saving position",
    val bookmarkSync: BookmarkSyncStatus? = null,
    val moonAheadDismissed: Boolean = false,
    val bookmarkSyncBusy: Boolean = false,
    val bookmarkSyncFeedback: String? = null,
    val bookmarkSyncFeedbackIsError: Boolean = false,
)

/**
 * Unified Media3 player controller powering MyLibrary streams, offline downloaded audiobooks,
 * and local Android Downloads files (both multi-file AND single-file .m4b with internal chapter markers)
 * with identical controls, shake-to-extend sleep timer (fade-out + auto-pins), and WebDAV bookmark sync.
 */
class AudiobookPlayerController(
    private val context: Context,
    private val settingsStore: SettingsStore,
    private val bookmarkRepository: BookmarkRepository,
    private val apiClient: MyLibraryApiClient? = null,
    private val downloader: AudiobookDownloader? = null,
    private val offlineBookLookup: ((String) -> Audiobook?)? = null,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private var controller: MediaController? = null
    private var openBookJob: Job? = null
    private var sceneSyncJob: Job? = null
    private var progressTickJob: Job? = null
    private var sleepTimerJob: Job? = null
    private var postSleepGraceJob: Job? = null
    private var undoClearJob: Job? = null
    private var chapterPauseJob: Job? = null
    private var chapterPauseWakeLock: PowerManager.WakeLock? = null
    private var suppressPauseTimestampUntilMs: Long = 0L
    private var postSleepGraceUntilMs: Long = 0L
    private var lastAutoSaveMs: Long = 0L
    private var lastPausedAtMs: Long = 0L
    private var lastWidgetPushMs: Long = 0L
    private var singleFileVirtualMode: Boolean = false
    private var virtualEndOfChapterIdx: Int = -1
    private var pendingSeekChapterIdx: Int = -1
    private var pendingSeekTargetSec: Double = -1.0
    private var pendingSeekUntilMs: Long = 0L

    private val shakeDetector = ShakeDetector(context = context) {
        scope.launch(Dispatchers.Main.immediate) {
            handlePhoneShake()
        }
    }

    private val _state = MutableStateFlow(
        PlayerUiState(
            volumeBoostDb = settingsStore.current.volumeBoostDb,
            skipSilence = settingsStore.current.skipSilence,
            chapterPauseSeconds = settingsStore.current.chapterPauseSeconds,
        )
    )
    val state: StateFlow<PlayerUiState> = _state.asStateFlow()

    val supportedSpeeds = listOf(0.75f, 0.9f, 1.0f, 1.15f, 1.25f, 1.5f, 1.75f, 2.0f)

    init {
        scope.launch {
            settingsStore.settings.collect { s ->
                _state.update {
                    it.copy(
                        volumeBoostDb = s.volumeBoostDb,
                        skipSilence = s.skipSilence,
                        chapterPauseSeconds = s.chapterPauseSeconds,
                    )
                }
            }
        }
    }

    private fun isSingleFileVirtualBook(book: Audiobook): Boolean {
        if (book.chapters.size < 2) return false
        val firstUri = book.chapters.first().uri
        return book.chapters.all { it.uri == firstUri && it.endMs > it.startMs }
    }

    suspend fun ensureConnected(): MediaController {
        controller?.let { if (it.isConnected) return it }
        val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
        val mc = MediaController.Builder(context, token).buildAsync().await()
        mc.addListener(playerListener)
        controller = mc
        val cur = settingsStore.current
        sendAudioEnhancementsToService(mc, cur.volumeBoostDb, cur.skipSilence)
        _state.update { it.copy(volumeBoostDb = cur.volumeBoostDb, skipSilence = cur.skipSilence) }
        startProgressTicker()
        return mc
    }

    private fun sendAudioEnhancementsToService(mc: MediaController, boostDb: Int, skipSilence: Boolean) {
        runCatching {
            val args = Bundle().apply {
                putInt(PlaybackService.ARG_VOLUME_BOOST_DB, boostDb.coerceIn(0, 12))
                putBoolean(PlaybackService.ARG_SKIP_SILENCE, skipSilence)
            }
            mc.sendCustomCommand(
                SessionCommand(PlaybackService.CMD_SET_AUDIO_ENHANCEMENTS, Bundle.EMPTY),
                args,
            )
        }
    }

    fun setAudioEnhancements(volumeBoostDb: Int, skipSilence: Boolean) {
        val clamped = volumeBoostDb.coerceIn(0, 12)
        settingsStore.update { it.copy(volumeBoostDb = clamped, skipSilence = skipSilence) }
        _state.update { it.copy(volumeBoostDb = clamped, skipSilence = skipSilence) }
        controller?.let { sendAudioEnhancementsToService(it, clamped, skipSilence) }
    }

    fun setChapterPauseSeconds(seconds: Int) {
        val clamped = seconds.coerceIn(0, 30)
        settingsStore.update { it.copy(chapterPauseSeconds = clamped) }
        _state.update { it.copy(chapterPauseSeconds = clamped) }
        if (clamped == 0 && _state.value.chapterPauseRemainingSec > 0) {
            cancelChapterTransitionPause()
            controller?.play()
        }
    }

    private fun releaseChapterPauseWakeLock() {
        runCatching {
            chapterPauseWakeLock?.let { wl ->
                if (wl.isHeld) wl.release()
            }
        }
        chapterPauseWakeLock = null
    }

    fun cancelChapterTransitionPause() {
        chapterPauseJob?.cancel()
        chapterPauseJob = null
        releaseChapterPauseWakeLock()
        if (_state.value.chapterPauseRemainingSec > 0) {
            _state.update { it.copy(chapterPauseRemainingSec = 0) }
        }
    }

    fun stayPausedDuringChapterGap() {
        cancelChapterTransitionPause()
        lastPausedAtMs = System.currentTimeMillis()
        controller?.pause()
        val chNum = _state.value.chapterIndex + 1
        _state.update {
            it.copy(
                isPlaying = false,
                chapterPauseRemainingSec = 0,
                saveStatusText = "Paused at start of Ch. $chNum",
            )
        }
        persistPosition()
        pushWidgetUpdate(force = true)
    }

    private fun startChapterTransitionPause(pauseSecs: Int, nextChapterIdx: Int) {
        val secs = pauseSecs.coerceIn(1, 30)
        val mc = controller ?: return
        cancelChapterTransitionPause()

        // Hold a bounded partial wake lock so screen-off Doze never stalls the 5s pause timer
        runCatching {
            val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
            chapterPauseWakeLock = pm?.newWakeLock(
                PowerManager.PARTIAL_WAKE_LOCK,
                "MyLibraryAudio:ChapterPause",
            )?.apply {
                setReferenceCounted(false)
                acquire((secs + 4) * 1000L)
            }
        }

        suppressPauseTimestampUntilMs = System.currentTimeMillis() + 1500L
        mc.pause()
        lastPausedAtMs = 0L
        val chNum = nextChapterIdx + 1
        _state.update {
            it.copy(
                isPlaying = false,
                chapterPauseRemainingSec = secs,
                saveStatusText = "⏸ Chapter pause (${secs}s) — Ch. $chNum up next",
            )
        }
        persistPosition()
        pushWidgetUpdate(force = true)

        chapterPauseJob = scope.launch {
            try {
                for (rem in secs downTo 1) {
                    _state.update {
                        it.copy(
                            chapterPauseRemainingSec = rem,
                            saveStatusText = "⏸ Chapter pause (${rem}s) — Ch. $chNum up next",
                        )
                    }
                    delay(1000L)
                }
                _state.update {
                    it.copy(
                        chapterPauseRemainingSec = 0,
                        saveStatusText = "Playing Ch. $chNum",
                    )
                }
                lastPausedAtMs = 0L
                controller?.let { c ->
                    c.volume = 1.0f
                    c.play()
                }
                pushWidgetUpdate(force = true)
            } finally {
                releaseChapterPauseWakeLock()
                chapterPauseJob = null
            }
        }
    }

    private fun pushWidgetUpdate(force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (!force && now - lastWidgetPushMs < 4_500L) return
        val st = _state.value
        val book = st.currentBook ?: return
        lastWidgetPushMs = now
        val sleepTag = when (st.sleepTimer.mode) {
            SleepTimerMode.MINUTES -> "💤 ${formatHms(st.sleepTimer.remainingSec.toDouble())}"
            SleepTimerMode.END_OF_CHAPTER -> "💤 End Ch."
            SleepTimerMode.OFF -> ""
        }
        AudiobookWidgetProvider.saveSnapshotAndRefresh(
            context = context,
            title = book.title,
            chapterLine = if (st.isAtEndOfBook) {
                "✓ End of Book (Ch.${st.chapterIndex + 1}/${book.chapters.size})"
            } else {
                "Ch.${st.chapterIndex + 1}/${book.chapters.size}: ${st.chapterTitle}"
            },
            positionSec = st.positionSec,
            chapterDurSec = st.chapterDurationSec,
            overallPct = st.overallProgressPct,
            isPlaying = st.isPlaying,
            sleepTag = sleepTag,
        )
    }

    private fun applyOptimisticPosition(
        book: Audiobook,
        chapterIdx: Int,
        posInChapterSec: Double,
        chDurSec: Double,
        atEndOfBook: Boolean,
        holdMs: Long = 1600L,
    ) {
        val safeIdx = chapterIdx.coerceIn(0, book.chapters.lastIndex)
        val ch = book.chapters[safeIdx]
        val effChDur = chDurSec.takeIf { it > 0.0 } ?: ch.durationSec.coerceAtLeast(0.0)
        val cleanPos = if (effChDur > 0.0) posInChapterSec.coerceIn(0.0, effChDur) else posInChapterSec.coerceAtLeast(0.0)
        val totDur = _state.value.totalDurationSec.takeIf { it > 0.0 }
            ?: book.totalDurationSec.takeIf { it > 0.0 }
            ?: book.chapters.sumOf { it.durationSec }.takeIf { it > 0.0 }
            ?: effChDur
        val totEl = if (atEndOfBook) totDur else computeTotalElapsed(book, safeIdx, cleanPos)
        val pct = if (atEndOfBook) {
            100.0
        } else if (totDur > 0.0) {
            ((totEl / totDur) * 100.0).coerceIn(0.0, 100.0)
        } else {
            0.0
        }
        pendingSeekChapterIdx = safeIdx
        pendingSeekTargetSec = if (atEndOfBook) effChDur else cleanPos
        pendingSeekUntilMs = System.currentTimeMillis() + holdMs
        _state.update { st ->
            st.copy(
                chapterIndex = safeIdx,
                chapterTitle = ch.title,
                positionSec = if (atEndOfBook) effChDur else cleanPos,
                chapterDurationSec = effChDur,
                totalElapsedSec = totEl,
                totalDurationSec = totDur,
                overallProgressPct = pct,
                isPlaying = if (atEndOfBook) false else st.isPlaying,
                isBuffering = if (atEndOfBook) false else st.isBuffering,
                isAtEndOfBook = atEndOfBook,
                saveStatusText = if (atEndOfBook) "✓ Reached End of Book (100%)" else st.saveStatusText,
            )
        }
    }

    private val playerListener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            _state.update {
                it.copy(
                    isPlaying = isPlaying,
                    isAtEndOfBook = if (isPlaying) false else it.isAtEndOfBook,
                )
            }
            if (!isPlaying && _state.value.currentBook != null) {
                val suppressed = System.currentTimeMillis() < suppressPauseTimestampUntilMs ||
                    _state.value.chapterPauseRemainingSec > 0
                if (!suppressed) {
                    lastPausedAtMs = System.currentTimeMillis()
                    persistPosition()
                }
            }
            pushWidgetUpdate(force = true)
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            _state.update { it.copy(isBuffering = playbackState == Player.STATE_BUFFERING) }
            val book = _state.value.currentBook
            val mc = controller
            if (playbackState == Player.STATE_ENDED && book != null && book.chapters.isNotEmpty()) {
                val lastIdx = book.chapters.lastIndex
                val isFinalChapter = singleFileVirtualMode || (mc != null && mc.currentMediaItemIndex >= lastIdx)
                if (!isFinalChapter) {
                    // Do not mark 100% finished or restart from Ch. 1 if playback ended prematurely on an earlier chapter
                    persistPosition()
                    pushWidgetUpdate(force = true)
                    return
                }
                val lastCh = book.chapters[lastIdx]
                val lastDur = (_state.value.chapterDurationSec.takeIf { it > 0.0 && _state.value.chapterIndex == lastIdx }
                    ?: lastCh.durationSec).coerceAtLeast(0.0)
                applyOptimisticPosition(
                    book = book,
                    chapterIdx = lastIdx,
                    posInChapterSec = lastDur,
                    chDurSec = lastDur,
                    atEndOfBook = true,
                    holdMs = 3000L,
                )
                if (_state.value.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) {
                    cancelSleepTimer(note = "💤 Stopped at End of Book (Position & Bookmark Saved)")
                    persistPosition("💤 Sleep Timer Stopped (End of Book)")
                } else {
                    persistPosition()
                }
                pushWidgetUpdate(force = true)
            }
        }

        override fun onPlayerError(error: PlaybackException) {
            val curSt = _state.value
            val book = curSt.currentBook ?: return
            val curIdx = curSt.chapterIndex.coerceIn(0, book.chapters.lastIndex)
            val curPosSec = curSt.positionSec.coerceAtLeast(0.0)
            persistPosition()

            val failedUri = book.chapters.getOrNull(curIdx)?.uri.orEmpty()
            val isRemoteUri = failedUri.startsWith("http://", ignoreCase = true) || failedUri.startsWith("https://", ignoreCase = true)
            if (isRemoteUri) {
                val offlineCopy = offlineBookLookup?.invoke(book.id)
                if (offlineCopy != null && curIdx in offlineCopy.chapters.indices) {
                    val savedBm = book.bookmarkState?.copy(
                        chapterIndex = curIdx,
                        positionSec = curPosSec,
                        updatedEpoch = System.currentTimeMillis() / 1000.0,
                    )
                    openAudiobook(
                        offlineCopy.copy(bookmarkState = savedBm),
                        autoPlay = curSt.isPlaying,
                        preferBookBookmarkState = true,
                    )
                    return
                }
            }

            _state.update {
                it.copy(
                    isPlaying = false,
                    isBuffering = false,
                    saveStatusText = "Playback paused (${error.errorCodeName}) at Ch.${curIdx + 1} @ ${formatHms(curPosSec)} — tap Play to resume",
                )
            }
            pushWidgetUpdate(force = true)
        }

        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            val st = _state.value
            val mc = controller ?: return
            if (!singleFileVirtualMode &&
                reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO &&
                st.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER
            ) {
                cancelChapterTransitionPause()
                mc.pause()
                cancelSleepTimer(note = "💤 Stopped at End of Chapter (Position & Bookmark Saved)")
                persistPosition("💤 Sleep Timer Stopped (End of Chapter)")
                startPostSleepShakeGraceWindow()
                syncPositionFromPlayer()
                return
            }
            if (!singleFileVirtualMode && reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) {
                syncPositionFromPlayer()
                val pauseSecs = settingsStore.current.chapterPauseSeconds
                if (pauseSecs > 0) {
                    val book = _state.value.currentBook
                    val nextIdx = if (book != null && book.chapters.isNotEmpty()) {
                        mc.currentMediaItemIndex.coerceIn(0, book.chapters.lastIndex)
                    } else {
                        mc.currentMediaItemIndex.coerceAtLeast(0)
                    }
                    startChapterTransitionPause(pauseSecs, nextIdx)
                    return
                }
            }
            if (System.currentTimeMillis() < pendingSeekUntilMs && pendingSeekChapterIdx >= 0) {
                return
            }
            syncPositionFromPlayer()
            persistPosition()
        }
    }

    fun openAudiobook(book: Audiobook, autoPlay: Boolean = false, preferBookBookmarkState: Boolean = false) {
        if (book.chapters.isEmpty()) return
        cancelChapterTransitionPause()
        val preserveFeedback = if (_state.value.currentBook?.id == book.id) _state.value.bookmarkSyncFeedback else null
        val preserveFeedbackErr = if (_state.value.currentBook?.id == book.id) _state.value.bookmarkSyncFeedbackIsError else false
        openBookJob?.cancel()
        openBookJob = scope.launch {
            val mc = ensureConnected()
            val isOfflineSource = book.source == AudiobookSource.MYLIBRARY_DOWNLOADED ||
                book.source == AudiobookSource.LOCAL_DOWNLOADS ||
                (apiClient?.isLikelyOffline() == true)
            val mergedBm = if (preferBookBookmarkState && book.bookmarkState != null) {
                book.bookmarkState
            } else {
                bookmarkRepository.resolveMergedState(book.webdavKey, book.bookmarkState, skipRemote = isOfflineSource)
            }
            val lastIdx = book.chapters.lastIndex
            val lastCh = book.chapters[lastIdx]
            val rawResumeChapter = (mergedBm?.chapterIndex ?: 0).coerceIn(0, lastIdx)
            val rawResumeSec = (mergedBm?.positionSec ?: 0.0).coerceAtLeast(0.0)
            val rate = (mergedBm?.playbackRate ?: 1.0f).coerceIn(0.5f, 3.0f)
            val totalDur = if (book.totalDurationSec > 0.0) book.totalDurationSec else book.chapters.sumOf { it.durationSec }
            val rawTotEl = computeTotalElapsed(book, rawResumeChapter, rawResumeSec)
            val computedPct = if (totalDur > 0.0) ((rawTotEl / totalDur) * 100.0).coerceIn(0.0, 100.0) else (mergedBm?.progressPct ?: 0.0)

            // Only treat as at-end-of-book when on the final chapter (so newly added Read-to-Me chapters resume cleanly!)
            val nearFinalChapterEnd = rawResumeChapter == lastIdx &&
                lastCh.durationSec > 0.0 &&
                rawResumeSec >= (lastCh.durationSec - 2.5).coerceAtLeast(1.0)
            val alreadyAtEnd = rawResumeChapter == lastIdx &&
                ((mergedBm?.effectivelyFinished == true) || computedPct >= 98.5 || nearFinalChapterEnd)

            val resumeChapter = if (alreadyAtEnd) lastIdx else rawResumeChapter
            val activeCh = book.chapters[resumeChapter]
            val displayPosSec = if (alreadyAtEnd) {
                activeCh.durationSec.takeIf { it > 0.0 } ?: rawResumeSec
            } else {
                rawResumeSec
            }
            val playerSeekInChapterMs = if (alreadyAtEnd) {
                ((displayPosSec - 0.25).coerceAtLeast(0.0) * 1000.0).toLong()
            } else {
                (displayPosSec * 1000.0).toLong().coerceAtLeast(0L)
            }
            val shouldPlay = autoPlay && !alreadyAtEnd

            singleFileVirtualMode = isSingleFileVirtualBook(book)
            virtualEndOfChapterIdx = -1
            pendingSeekChapterIdx = resumeChapter
            pendingSeekTargetSec = displayPosSec
            pendingSeekUntilMs = System.currentTimeMillis() + if (!shouldPlay) 8000L else if (alreadyAtEnd) 3000L else 1800L

            if (singleFileVirtualMode) {
                val targetCh = book.chapters[resumeChapter]
                val filePosMs = (targetCh.startMs + playerSeekInChapterMs).coerceAtLeast(0L)
                val singleItem = MediaItem.Builder()
                    .setUri(Uri.parse(targetCh.uri))
                    .setMediaId(book.id)
                    .setMediaMetadata(
                        MediaMetadata.Builder()
                            .setTitle(targetCh.title.ifBlank { book.title })
                            .setAlbumTitle(book.title)
                            .setArtist(book.authors.ifBlank { "Audiobook" })
                            .apply {
                                if (!book.coverUrl.isNullOrBlank()) {
                                    setArtworkUri(Uri.parse(book.coverUrl))
                                }
                            }
                            .build()
                    )
                    .build()
                mc.volume = 1.0f
                mc.setMediaItems(listOf(singleItem), 0, filePosMs)
            } else {
                val mediaItems = book.chapters.map { ch ->
                    MediaItem.Builder()
                        .setUri(Uri.parse(ch.uri))
                        .setMediaId("${book.id}:${ch.index}")
                        .setMediaMetadata(
                            MediaMetadata.Builder()
                                .setTitle(ch.title.ifBlank { "Chapter ${ch.index + 1}" })
                                .setAlbumTitle(book.title)
                                .setArtist(book.authors.ifBlank { "Audiobook" })
                                .apply {
                                    if (!book.coverUrl.isNullOrBlank()) {
                                        setArtworkUri(Uri.parse(book.coverUrl))
                                    }
                                }
                                .build()
                        )
                        .build()
                }
                mc.volume = 1.0f
                mc.setMediaItems(mediaItems, resumeChapter, playerSeekInChapterMs)
            }

            mc.playbackParameters = PlaybackParameters(rate)
            mc.playWhenReady = shouldPlay
            mc.prepare()
            if (shouldPlay) {
                mc.play()
            } else {
                mc.pause()
            }

            val totEl = if (alreadyAtEnd) totalDur else computeTotalElapsed(book, resumeChapter, displayPosSec)
            val pct = if (alreadyAtEnd) 100.0 else if (totalDur > 0) ((totEl / totalDur) * 100.0).coerceIn(0.0, 100.0) else 0.0

            _state.value = PlayerUiState(
                currentBook = book.copy(bookmarkState = mergedBm),
                chapterIndex = resumeChapter,
                chapterTitle = activeCh.title,
                positionSec = displayPosSec,
                chapterDurationSec = activeCh.durationSec.takeIf { it > 0.0 } ?: displayPosSec,
                totalElapsedSec = totEl,
                totalDurationSec = totalDur,
                overallProgressPct = pct,
                isPlaying = shouldPlay,
                isAtEndOfBook = alreadyAtEnd,
                playbackRate = rate,
                volumeBoostDb = settingsStore.current.volumeBoostDb,
                skipSilence = settingsStore.current.skipSilence,
                chapterPauseSeconds = settingsStore.current.chapterPauseSeconds,
                bookmarks = mergedBm?.bookmarks ?: emptyList(),
                sleepTimer = SleepTimerState(startedMinutes = mergedBm?.sleepTimerMinutes ?: 30),
                bookmarkSync = book.bookmarkSync,
                moonAheadDismissed = false,
                bookmarkSyncFeedback = preserveFeedback,
                bookmarkSyncFeedbackIsError = preserveFeedbackErr,
                saveStatusText = when {
                    alreadyAtEnd -> "✓ At End of Book — Tap Play to listen from Ch. 1"
                    !shouldPlay && mergedBm != null -> "Paused at Ch.${resumeChapter + 1} @ ${formatHms(displayPosSec)} — tap Play"
                    !shouldPlay -> "Ready at Ch.${resumeChapter + 1} — tap Play"
                    mergedBm != null -> "Resumed Ch.${resumeChapter + 1} @ ${formatHms(displayPosSec)}"
                    else -> "Auto-saving position"
                },
            )
            lastAutoSaveMs = System.currentTimeMillis()
            lastPausedAtMs = 0L
            pushWidgetUpdate(force = true)
            autoPullSceneIllustrationsForBook(book)
        }
    }

    fun updateCurrentBookSceneIllustrations(
        bookId: String,
        scenes: List<SceneIllustration>,
        allowEmpty: Boolean = false,
    ) {
        if (scenes.isEmpty() && !allowEmpty) return
        _state.update { st ->
            val cur = st.currentBook ?: return@update st
            if (cur.id != bookId) st else st.copy(currentBook = cur.copy(sceneIllustrations = scenes))
        }
    }

    private suspend fun resolveServerAudiobookId(book: Audiobook): String? {
        val client = apiClient ?: return null
        if (book.source != AudiobookSource.LOCAL_DOWNLOADS) return book.id
        val q = book.title.trim()
        if (q.isBlank()) return null
        val candidates = client.fetchAudiobookList(query = q, perPage = 10).getOrNull()?.first.orEmpty()
        val matched = candidates.firstOrNull {
            (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey) ||
                it.title.equals(q, ignoreCase = true)
        } ?: candidates.firstOrNull()
        return matched?.id
    }

    suspend fun redoSceneIllustration(sceneId: String, customPrompt: String): Result<String> =
        withContext(Dispatchers.IO) {
            val client = apiClient ?: return@withContext Result.failure(IllegalStateException("API client unavailable"))
            val book = _state.value.currentBook ?: return@withContext Result.failure(IllegalStateException("No active book"))
            val targetId = resolveServerAudiobookId(book)
                ?: return@withContext Result.failure(IllegalStateException("Could not match book on server"))

            client.regenerateSceneOnServer(targetId, sceneId, customPrompt).getOrElse { err ->
                return@withContext Result.failure(err)
            }
            val freshScenes = client.fetchAudiobookDetail(targetId).getOrNull()?.sceneIllustrations.orEmpty()
            val finalScenes = if (book.source != AudiobookSource.LOCAL_DOWNLOADS && downloader?.isDownloaded(book.id) == true) {
                downloader.syncSceneIllustrationsForDownload(book.id, freshScenes)
            } else {
                freshScenes
            }
            withContext(Dispatchers.Main.immediate) {
                updateCurrentBookSceneIllustrations(book.id, finalScenes, allowEmpty = true)
            }
            Result.success("✓ Scene updated & [Illustrated].epub rebuilt")
        }

    suspend fun removeSceneIllustration(sceneId: String): Result<String> =
        withContext(Dispatchers.IO) {
            val client = apiClient ?: return@withContext Result.failure(IllegalStateException("API client unavailable"))
            val book = _state.value.currentBook ?: return@withContext Result.failure(IllegalStateException("No active book"))
            val targetId = resolveServerAudiobookId(book)
                ?: return@withContext Result.failure(IllegalStateException("Could not match book on server"))

            client.deleteSceneOnServer(targetId, sceneId).getOrElse { err ->
                return@withContext Result.failure(err)
            }
            val freshScenes = client.fetchAudiobookDetail(targetId).getOrNull()?.sceneIllustrations.orEmpty()
            val finalScenes = if (book.source != AudiobookSource.LOCAL_DOWNLOADS && downloader?.isDownloaded(book.id) == true) {
                downloader.syncSceneIllustrationsForDownload(book.id, freshScenes, allowEmptyClear = true)
            } else {
                freshScenes
            }
            withContext(Dispatchers.Main.immediate) {
                updateCurrentBookSceneIllustrations(book.id, finalScenes, allowEmpty = true)
            }
            Result.success("✓ Removed scene (${finalScenes.size} remaining)")
        }

    private fun autoPullSceneIllustrationsForBook(book: Audiobook) {
        sceneSyncJob?.cancel()
        if (!settingsStore.current.featureSceneIllustrations) return
        val client = apiClient ?: return
        val dl = downloader
        val alreadyStreamFresh = book.source == AudiobookSource.MYLIBRARY_STREAM &&
            book.sceneIllustrations.isNotEmpty() &&
            dl?.isDownloaded(book.id) != true
        if (alreadyStreamFresh) return

        sceneSyncJob = scope.launch(Dispatchers.IO) {
            if (client.isLikelyOffline()) {
                // Even when offline, if book came in without scenes, check local downloaded manifest
                if (book.sceneIllustrations.isEmpty() && dl?.isDownloaded(book.id) == true) {
                    val cached = offlineBookLookup?.invoke(book.id)?.sceneIllustrations.orEmpty()
                    if (cached.isNotEmpty()) {
                        withContext(Dispatchers.Main.immediate) {
                            updateCurrentBookSceneIllustrations(book.id, cached)
                        }
                    }
                }
                return@launch
            }

            val remoteScenes: List<SceneIllustration> = when (book.source) {
                AudiobookSource.LOCAL_DOWNLOADS -> {
                    val q = book.title.trim()
                    if (q.isBlank()) emptyList()
                    else {
                        val candidates = client.fetchAudiobookList(query = q, perPage = 10).getOrNull()?.first.orEmpty()
                        val matched = candidates.firstOrNull {
                            (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey) ||
                                it.title.equals(q, ignoreCase = true)
                        } ?: candidates.firstOrNull()
                        if (matched != null) {
                            client.fetchAudiobookDetail(matched.id).getOrNull()?.sceneIllustrations.orEmpty()
                        } else emptyList()
                    }
                }
                else -> {
                    if (book.sceneIllustrations.isNotEmpty() && book.sceneIllustrations.none { it.imageUrl.startsWith("file:") }) {
                        book.sceneIllustrations
                    } else {
                        client.fetchAudiobookDetail(book.id).getOrNull()?.sceneIllustrations.orEmpty()
                    }
                }
            }

            if (remoteScenes.isEmpty()) return@launch
            val finalScenes = if (book.source != AudiobookSource.LOCAL_DOWNLOADS && dl?.isDownloaded(book.id) == true) {
                dl.syncSceneIllustrationsForDownload(book.id, remoteScenes)
            } else {
                remoteScenes
            }
            withContext(Dispatchers.Main.immediate) {
                updateCurrentBookSceneIllustrations(book.id, finalScenes)
            }
        }
    }

    fun restartBook(autoPlay: Boolean = false) {
        jumpToChapter(0, startSec = 0.0, autoPlay = autoPlay, recordUndo = true)
        _state.update { it.copy(saveStatusText = "Reset to Ch. 1 @ 0:00" + if (autoPlay) "" else " — tap Play") }
    }

    fun replayCurrentChapter(autoPlay: Boolean = false) {
        val chIdx = _state.value.chapterIndex
        jumpToChapter(chIdx, startSec = 0.0, autoPlay = autoPlay, recordUndo = true)
        _state.update { it.copy(saveStatusText = "Reset Ch. ${chIdx + 1} @ 0:00" + if (autoPlay) "" else " — tap Play") }
    }

    fun togglePlayPause() {
        val mc = controller ?: return
        if (_state.value.currentBook == null) return
        if (_state.value.chapterPauseRemainingSec > 0) {
            cancelChapterTransitionPause()
            lastPausedAtMs = 0L
            mc.volume = 1.0f
            mc.play()
            _state.update { it.copy(saveStatusText = "Playing Ch. ${it.chapterIndex + 1}") }
            pushWidgetUpdate(force = true)
            return
        }
        if (mc.isPlaying) {
            lastPausedAtMs = System.currentTimeMillis()
            mc.pause()
            persistPosition()
            pushWidgetUpdate(force = true)
        } else {
            val curSt = _state.value
            val lastIdx = curSt.currentBook?.chapters?.lastIndex ?: 0
            if (curSt.isAtEndOfBook || (mc.playbackState == Player.STATE_ENDED && curSt.chapterIndex >= lastIdx)) {
                restartBook(autoPlay = true)
                return
            }
            if (mc.playbackState == Player.STATE_IDLE) {
                jumpToChapter(curSt.chapterIndex, curSt.positionSec, autoPlay = true, recordUndo = false)
                return
            }
            mc.volume = 1.0f
            val rewindSec = computeSmartAutoRewindSec()
            if (rewindSec > 0) {
                val basePosMs = if (System.currentTimeMillis() < pendingSeekUntilMs && pendingSeekTargetSec >= 0.0) {
                    (pendingSeekTargetSec * 1000.0).toLong()
                } else {
                    mc.currentPosition
                }
                val targetMs = (basePosMs - rewindSec * 1000L).coerceAtLeast(0L)
                mc.seekTo(targetMs)
                _state.update { it.copy(saveStatusText = "Auto-rewound -${rewindSec}s on resume") }
            }
            lastPausedAtMs = 0L
            mc.play()
            pushWidgetUpdate(force = true)
        }
    }

    private fun computeSmartAutoRewindSec(): Int {
        if (!settingsStore.current.smartAutoRewind || lastPausedAtMs <= 0L) return 0
        val pausedSec = (System.currentTimeMillis() - lastPausedAtMs) / 1000L
        return when {
            pausedSec >= 3600L -> 30
            pausedSec >= 600L -> 15
            pausedSec >= 60L -> 5
            else -> 0
        }
    }

    private fun recordJumpOrigin(isCrossChapter: Boolean, deltaSec: Double) {
        val st = _state.value
        if (st.currentBook == null) return
        if (!isCrossChapter && abs(deltaSec) < 20.0) return

        val snapshot = JumpUndoSnapshot(
            chapterIndex = st.chapterIndex,
            chapterTitle = st.chapterTitle,
            positionSec = st.positionSec,
        )
        _state.update { it.copy(undoJump = snapshot) }
        undoClearJob?.cancel()
        undoClearJob = scope.launch {
            delay(8_500L)
            _state.update { cur -> if (cur.undoJump === snapshot) cur.copy(undoJump = null) else cur }
        }

        if (settingsStore.current.autoBookmarkBeforeJump && (isCrossChapter || abs(deltaSec) >= 60.0)) {
            val book = st.currentBook
            val origIdx = st.chapterIndex
            val origTitle = st.chapterTitle.ifBlank { "Chapter ${origIdx + 1}" }
            val origPos = st.positionSec
            val origEl = st.totalElapsedSec
            val origDur = st.totalDurationSec
            scope.launch {
                val updated = bookmarkRepository.addBookmarkPinOnly(
                    book = book,
                    pinChapterIndex = origIdx,
                    pinChapterTitle = origTitle,
                    pinPositionSec = origPos,
                    pinTotalElapsedSec = origEl,
                    totalDurationSec = origDur,
                    label = "Before Jump",
                )
                if (updated != null && _state.value.currentBook?.id == book.id) {
                    _state.update { it.copy(bookmarks = updated.bookmarks) }
                }
            }
        }
    }

    fun undoLastJump() {
        val snap = _state.value.undoJump ?: return
        undoClearJob?.cancel()
        _state.update { it.copy(undoJump = null) }
        val keepPlaying = controller?.isPlaying == true
        jumpToChapter(snap.chapterIndex, snap.positionSec, autoPlay = keepPlaying, recordUndo = false)
        _state.update {
            it.copy(saveStatusText = "Restored Ch.${snap.chapterIndex + 1} @ ${formatHms(snap.positionSec)}")
        }
    }

    fun dismissUndoJump() {
        undoClearJob?.cancel()
        _state.update { it.copy(undoJump = null) }
    }

    fun seekRelative(deltaSec: Int) {
        cancelChapterTransitionPause()
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        if (singleFileVirtualMode) {
            val totalMs = mc.duration.takeIf { it > 0L } ?: ((_state.value.totalDurationSec * 1000.0).toLong().coerceAtLeast(1L))
            val curIdx = _state.value.chapterIndex.coerceIn(0, book.chapters.lastIndex)
            val baseFileMs = if (System.currentTimeMillis() < pendingSeekUntilMs && pendingSeekChapterIdx in book.chapters.indices && pendingSeekTargetSec >= 0.0) {
                book.chapters[pendingSeekChapterIdx].startMs + (pendingSeekTargetSec * 1000.0).toLong()
            } else if (_state.value.isAtEndOfBook) {
                totalMs
            } else {
                mc.currentPosition.takeIf { it > 0L } ?: (book.chapters[curIdx].startMs + (_state.value.positionSec * 1000.0).toLong())
            }
            val targetMs = (baseFileMs + deltaSec * 1000L).coerceIn(0L, totalMs)
            if (targetMs >= (totalMs - 400L).coerceAtLeast(1L)) {
                if (mc.isPlaying) mc.pause()
                mc.seekTo((totalMs - 200L).coerceAtLeast(0L))
                val lastIdx = book.chapters.lastIndex
                val lastCh = book.chapters[lastIdx]
                val lastEndMs = maxOf(lastCh.endMs, totalMs)
                val lastDurSec = ((lastEndMs - lastCh.startMs).coerceAtLeast(1000L)) / 1000.0
                applyOptimisticPosition(book, lastIdx, lastDurSec, lastDurSec, atEndOfBook = true, holdMs = 2500L)
            } else {
                val tIdx = findVirtualChapterIndex(book, targetMs)
                val tCh = book.chapters[tIdx]
                val chEndMs = if (tIdx == book.chapters.lastIndex) maxOf(tCh.endMs, totalMs) else tCh.endMs
                val chDurSec = ((chEndMs - tCh.startMs).coerceAtLeast(1000L)) / 1000.0
                val posInChSec = ((targetMs - tCh.startMs).coerceAtLeast(0L)) / 1000.0
                mc.seekTo(targetMs)
                applyOptimisticPosition(book, tIdx, posInChSec, chDurSec, atEndOfBook = false, holdMs = 1600L)
            }
            persistPosition()
            pushWidgetUpdate(force = true)
            return
        }
        val baseSec = if (System.currentTimeMillis() < pendingSeekUntilMs &&
            pendingSeekChapterIdx == _state.value.chapterIndex &&
            pendingSeekTargetSec >= 0.0
        ) {
            pendingSeekTargetSec
        } else {
            _state.value.positionSec
        }
        seekToSec(baseSec + deltaSec)
    }

    fun seekToSec(targetSecInChapter: Double) {
        cancelChapterTransitionPause()
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        val chIdx = _state.value.chapterIndex.coerceIn(0, book.chapters.lastIndex)
        val ch = book.chapters[chIdx]
        val playerDurSec = if (!singleFileVirtualMode) mc.duration.takeIf { it > 0L }?.div(1000.0) else null
        val effectiveChDur = _state.value.chapterDurationSec.takeIf { it > 0.0 }
            ?: ch.durationSec.takeIf { it > 0.0 }
            ?: playerDurSec
            ?: 0.0
        val clampedSec = if (effectiveChDur > 0.0) {
            targetSecInChapter.coerceIn(0.0, effectiveChDur)
        } else {
            targetSecInChapter.coerceAtLeast(0.0)
        }
        recordJumpOrigin(isCrossChapter = false, deltaSec = clampedSec - _state.value.positionSec)

        val draggedToEnd = effectiveChDur > 0.0 && clampedSec >= (effectiveChDur - 0.5).coerceAtLeast(0.0)
        if (draggedToEnd && chIdx == book.chapters.lastIndex) {
            // Dragged to the end of the final chapter (paused or playing) -> land cleanly at End of Book (100%)
            if (mc.isPlaying) mc.pause()
            if (singleFileVirtualMode) {
                val totalFileMs = mc.duration.takeIf { it > 0L } ?: ((book.totalDurationSec * 1000.0).toLong().coerceAtLeast(ch.endMs))
                val endMs = maxOf(ch.endMs, totalFileMs)
                mc.seekTo((endMs - 200L).coerceAtLeast(ch.startMs))
            } else {
                val actualMaxMs = mc.duration.takeIf { it > 0L } ?: (effectiveChDur * 1000.0).toLong()
                mc.seekTo((actualMaxMs - 200L).coerceAtLeast(0L))
            }
            applyOptimisticPosition(book, chIdx, effectiveChDur, effectiveChDur, atEndOfBook = true, holdMs = 2500L)
            persistPosition()
            pushWidgetUpdate(force = true)
            return
        }

        if (draggedToEnd && chIdx < book.chapters.lastIndex) {
            if (mc.isPlaying) {
                // While actively playing, scrubbing to the very end of an intermediate chapter advances to the next chapter
                jumpToChapter(chIdx + 1, startSec = 0.0, autoPlay = true, recordUndo = false)
                return
            }
            // While paused, park cleanly at 100% of the current chapter without wrapping or snapping back
            if (singleFileVirtualMode) {
                val safeEndMs = (ch.endMs - 200L).coerceAtLeast(ch.startMs)
                mc.seekTo(safeEndMs)
            } else {
                val actualMaxMs = mc.duration.takeIf { it > 0L } ?: (effectiveChDur * 1000.0).toLong()
                mc.seekTo((actualMaxMs - 200L).coerceAtLeast(0L))
            }
            applyOptimisticPosition(book, chIdx, effectiveChDur, effectiveChDur, atEndOfBook = false, holdMs = 2500L)
            persistPosition()
            pushWidgetUpdate(force = true)
            return
        }

        val offsetMs = (clampedSec * 1000.0).toLong().coerceAtLeast(0L)
        if (singleFileVirtualMode) {
            mc.seekTo((ch.startMs + offsetMs).coerceAtLeast(0L))
        } else {
            val maxSeekMs = mc.duration.takeIf { it > 0L }?.let { (it - 150L).coerceAtLeast(0L) }
            mc.seekTo(if (maxSeekMs != null) offsetMs.coerceAtMost(maxSeekMs) else offsetMs)
        }
        applyOptimisticPosition(book, chIdx, clampedSec, effectiveChDur, atEndOfBook = false, holdMs = 1600L)
        persistPosition()
        pushWidgetUpdate(force = true)
    }

    /** Matches MyLibrary web: restarts chapter if >10s into current chapter, else goes to previous chapter. */
    fun prevChapter() {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        val idx = _state.value.chapterIndex.coerceIn(0, book.chapters.lastIndex)
        if (_state.value.positionSec > 10.0) {
            jumpToChapter(idx, startSec = 0.0, autoPlay = mc.isPlaying, recordUndo = true)
            return
        }
        val prevIdx = (idx - 1).coerceAtLeast(0)
        jumpToChapter(prevIdx, startSec = 0.0, autoPlay = mc.isPlaying, recordUndo = prevIdx != idx)
    }

    fun nextChapter() {
        val book = _state.value.currentBook ?: return
        val nextIdx = _state.value.chapterIndex + 1
        if (nextIdx < book.chapters.size) {
            val keepPlaying = controller?.isPlaying == true
            jumpToChapter(nextIdx, startSec = 0.0, autoPlay = keepPlaying, recordUndo = true)
        }
    }

    fun jumpToChapter(
        chapterIndex: Int,
        startSec: Double = 0.0,
        autoPlay: Boolean = false,
        recordUndo: Boolean = true,
    ) {
        cancelChapterTransitionPause()
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        val clamped = chapterIndex.coerceIn(0, book.chapters.lastIndex)
        if (recordUndo) {
            val isCross = clamped != _state.value.chapterIndex
            recordJumpOrigin(isCrossChapter = isCross, deltaSec = startSec - _state.value.positionSec)
        }
        mc.volume = 1.0f
        val ch = book.chapters[clamped]
        val offsetMs = (startSec * 1000.0).toLong().coerceAtLeast(0L)
        if (singleFileVirtualMode) {
            mc.seekTo((ch.startMs + offsetMs).coerceAtLeast(0L))
            if (_state.value.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) {
                virtualEndOfChapterIdx = clamped
            }
        } else {
            mc.seekTo(clamped, offsetMs)
        }
        mc.playWhenReady = autoPlay
        if (mc.playbackState == Player.STATE_IDLE || mc.playbackState == Player.STATE_ENDED) {
            mc.prepare()
        }
        if (autoPlay) {
            mc.play()
        } else {
            mc.pause()
        }
        applyOptimisticPosition(
            book = book,
            chapterIdx = clamped,
            posInChapterSec = startSec.coerceAtLeast(0.0),
            chDurSec = ch.durationSec,
            atEndOfBook = false,
            holdMs = if (autoPlay) 2000L else 8000L,
        )
        _state.update { it.copy(isPlaying = autoPlay) }
        persistPosition()
        pushWidgetUpdate(force = true)
    }

    fun setPlaybackRate(rate: Float) {
        val clamped = rate.coerceIn(0.5f, 3.0f)
        controller?.playbackParameters = PlaybackParameters(clamped)
        _state.update { it.copy(playbackRate = clamped) }
        persistPosition()
    }

    fun addManualBookmark(label: String = "") {
        val finalLabel = label.trim().ifBlank { "Bookmark" }
        persistPosition(finalLabel)
    }

    fun updateCurrentBookInteresting(bookId: String, isInteresting: Boolean) {
        _state.update { st ->
            val cur = st.currentBook
            if (cur != null && cur.id == bookId) {
                st.copy(currentBook = cur.copy(isInteresting = isInteresting))
            } else st
        }
    }

    fun jumpToBookmark(pin: BookmarkPin) {
        val keepPlaying = controller?.isPlaying == true
        jumpToChapter(pin.chapterIndex, pin.positionSec, autoPlay = keepPlaying)
        _state.update {
            it.copy(
                saveStatusText = "Jumped to Ch.${pin.chapterIndex + 1} @ ${formatHms(pin.positionSec)}",
            )
        }
    }

    fun deleteBookmark(bookmarkId: String) {
        val book = _state.value.currentBook ?: return
        scope.launch {
            val updated = bookmarkRepository.deleteBookmarkPin(book, bookmarkId)
            if (updated != null) {
                _state.update { it.copy(bookmarks = updated.bookmarks) }
            }
        }
    }

    // -------------------------------------------------------------------------
    // Sleep Timer ("Play for X Minutes", "End of Chapter", + Shake-to-Extend)
    // -------------------------------------------------------------------------
    fun refreshShakeListenerState() {
        val enabled = settingsStore.current.shakeToExtendSleep
        val activeTimer = _state.value.sleepTimer.mode != SleepTimerMode.OFF
        val inGrace = System.currentTimeMillis() < postSleepGraceUntilMs
        if (enabled && (activeTimer || inGrace)) {
            shakeDetector.start()
        } else {
            shakeDetector.stop()
        }
    }

    private fun handlePhoneShake() {
        if (!settingsStore.current.shakeToExtendSleep) return
        val addMins = settingsStore.current.shakeExtendMinutes.coerceIn(1, 60)
        val st = _state.value.sleepTimer
        when {
            st.mode == SleepTimerMode.MINUTES -> {
                controller?.volume = 1.0f
                extendSleepTimer(addMins, note = "📳 Shaken — Extended +${addMins}m")
            }
            st.mode == SleepTimerMode.END_OF_CHAPTER -> {
                controller?.volume = 1.0f
                setSleepTimerMinutes(addMins, customNote = "📳 Shaken — Switched to +${addMins}m timer")
            }
            System.currentTimeMillis() < postSleepGraceUntilMs && _state.value.currentBook != null -> {
                // Grace window right after sleep timer paused playback: resume + add minutes!
                postSleepGraceUntilMs = 0L
                postSleepGraceJob?.cancel()
                controller?.let { mc ->
                    mc.volume = 1.0f
                    if (!mc.isPlaying) mc.play()
                }
                setSleepTimerMinutes(addMins, customNote = "📳 Shaken — Resumed playback (+${addMins}m)")
            }
        }
    }

    private fun startPostSleepShakeGraceWindow() {
        if (!settingsStore.current.shakeToExtendSleep) {
            shakeDetector.stop()
            return
        }
        postSleepGraceJob?.cancel()
        postSleepGraceUntilMs = System.currentTimeMillis() + 45_000L
        shakeDetector.start()
        postSleepGraceJob = scope.launch {
            delay(46_000L)
            if (System.currentTimeMillis() >= postSleepGraceUntilMs && _state.value.sleepTimer.mode == SleepTimerMode.OFF) {
                shakeDetector.stop()
            }
        }
    }

    fun setSleepTimerMinutes(minutes: Int, customNote: String = "") {
        val mins = minutes.coerceIn(1, 480)
        sleepTimerJob?.cancel()
        postSleepGraceJob?.cancel()
        postSleepGraceUntilMs = 0L
        virtualEndOfChapterIdx = -1
        controller?.volume = 1.0f
        val endsAt = System.currentTimeMillis() + mins * 60_000L
        _state.update {
            it.copy(
                sleepTimer = SleepTimerState(
                    mode = SleepTimerMode.MINUTES,
                    remainingSec = mins * 60,
                    startedMinutes = mins,
                    endsAtMs = endsAt,
                    statusNote = customNote,
                )
            )
        }
        refreshShakeListenerState()
        persistPosition("🕒 Sleep Timer Started (${mins}m)")

        sleepTimerJob = scope.launch {
            while (isActive) {
                val st = _state.value.sleepTimer
                if (st.mode != SleepTimerMode.MINUTES) break
                val remMs = st.endsAtMs - System.currentTimeMillis()
                if (remMs <= 0L) {
                    val minsPlayed = st.startedMinutes
                    controller?.let { mc ->
                        if (mc.isPlaying) mc.pause()
                        mc.volume = 1.0f
                    }
                    _state.update {
                        it.copy(
                            sleepTimer = SleepTimerState(
                                mode = SleepTimerMode.OFF,
                                remainingSec = 0,
                                startedMinutes = minsPlayed,
                                statusNote = "💤 Stopped after ${minsPlayed}m (Position & Bookmark Saved)",
                            )
                        )
                    }
                    persistPosition("💤 Sleep Timer Stopped (after ${minsPlayed}m)")
                    startPostSleepShakeGraceWindow()
                    break
                }
                val remSec = ceil(remMs / 1000.0).toInt()
                // Smooth 10-second fade-out before pausing
                controller?.let { mc ->
                    if (mc.isPlaying) {
                        mc.volume = if (remSec <= 10) (remSec / 10f).coerceAtLeast(0.08f) else 1.0f
                    }
                }
                _state.update { it.copy(sleepTimer = it.sleepTimer.copy(remainingSec = remSec)) }
                delay(1000L)
            }
        }
    }

    fun setSleepTimerEndOfChapter() {
        sleepTimerJob?.cancel()
        postSleepGraceJob?.cancel()
        postSleepGraceUntilMs = 0L
        controller?.volume = 1.0f
        virtualEndOfChapterIdx = _state.value.chapterIndex
        _state.update {
            it.copy(
                sleepTimer = it.sleepTimer.copy(
                    mode = SleepTimerMode.END_OF_CHAPTER,
                    remainingSec = 0,
                    endsAtMs = 0L,
                    statusNote = "",
                )
            )
        }
        refreshShakeListenerState()
        persistPosition("🕒 Sleep Timer Started (End of Chapter)")
    }

    fun extendSleepTimer(extraMinutes: Int = 10, note: String = "") {
        val st = _state.value.sleepTimer
        if (st.mode != SleepTimerMode.MINUTES) return
        val newEnd = maxOf(System.currentTimeMillis(), st.endsAtMs) + extraMinutes * 60_000L
        controller?.volume = 1.0f
        _state.update {
            it.copy(
                sleepTimer = st.copy(
                    endsAtMs = newEnd,
                    startedMinutes = st.startedMinutes + extraMinutes,
                    remainingSec = ceil((newEnd - System.currentTimeMillis()) / 1000.0).toInt().coerceAtLeast(1),
                    statusNote = note.ifBlank { st.statusNote },
                )
            )
        }
    }

    fun cancelSleepTimer(note: String = "") {
        sleepTimerJob?.cancel()
        sleepTimerJob = null
        postSleepGraceJob?.cancel()
        postSleepGraceUntilMs = 0L
        virtualEndOfChapterIdx = -1
        shakeDetector.stop()
        controller?.volume = 1.0f
        _state.update {
            it.copy(
                sleepTimer = it.sleepTimer.copy(
                    mode = SleepTimerMode.OFF,
                    remainingSec = 0,
                    endsAtMs = 0L,
                    statusNote = note,
                )
            )
        }
    }

    private fun startProgressTicker() {
        if (progressTickJob?.isActive == true) return
        progressTickJob = scope.launch {
            while (isActive) {
                syncPositionFromPlayer()
                val mc = controller
                if (mc != null && mc.isPlaying && _state.value.currentBook != null) {
                    val now = System.currentTimeMillis()
                    if (now - lastAutoSaveMs >= 5_000L) {
                        lastAutoSaveMs = now
                        persistPosition()
                    }
                    pushWidgetUpdate(force = false)
                }
                delay(1000L)
            }
        }
    }

    private fun findVirtualChapterIndex(book: Audiobook, filePosMs: Long): Int {
        val chapters = book.chapters
        if (chapters.isEmpty()) return 0
        for (i in chapters.indices) {
            val ch = chapters[i]
            val end = if (i == chapters.lastIndex) Long.MAX_VALUE else ch.endMs
            if (filePosMs >= ch.startMs && filePosMs < end) return i
        }
        return chapters.lastIndex
    }

    private fun syncPositionFromPlayer() {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        val curSt = _state.value

        // Keep End-of-Book state pinned while paused so background ticker never snaps back or replays
        if (curSt.isAtEndOfBook && !mc.isPlaying) {
            return
        }

        val nowMs = System.currentTimeMillis()
        val inPendingSeek = nowMs < pendingSeekUntilMs && pendingSeekChapterIdx >= 0
        if (!mc.isPlaying && (mc.playbackState == Player.STATE_IDLE || mc.playbackState == Player.STATE_BUFFERING) && pendingSeekChapterIdx >= 0) {
            return
        }

        if (singleFileVirtualMode) {
            val filePosMs = mc.currentPosition.coerceAtLeast(0L)
            val totalFileMs = mc.duration.takeIf { it > 0L } ?: ((book.totalDurationSec * 1000.0).toLong().coerceAtLeast(1L))
            val prevIdx = curSt.chapterIndex
            val idx = findVirtualChapterIndex(book, filePosMs)
            val ch = book.chapters[idx]

            // Check single-file virtual "End of Chapter" sleep timer boundary
            if (curSt.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER &&
                virtualEndOfChapterIdx >= 0 &&
                idx > virtualEndOfChapterIdx &&
                mc.isPlaying
            ) {
                mc.pause()
                cancelSleepTimer(note = "💤 Stopped at End of Chapter (Position & Bookmark Saved)")
                persistPosition("💤 Sleep Timer Stopped (End of Chapter)")
                startPostSleepShakeGraceWindow()
            }

            val chEndMs = if (idx == book.chapters.lastIndex) maxOf(ch.endMs, totalFileMs) else ch.endMs
            val rawPosInChSec = ((filePosMs - ch.startMs).coerceAtLeast(0L)) / 1000.0
            val chDurSec = ((chEndMs - ch.startMs).coerceAtLeast(1000L)) / 1000.0

            if (inPendingSeek && !(idx == pendingSeekChapterIdx && abs(rawPosInChSec - pendingSeekTargetSec) <= 0.65)) {
                return
            }
            val posInChSec = if (!mc.isPlaying && idx == curSt.chapterIndex &&
                curSt.positionSec >= chDurSec - 0.5 && rawPosInChSec >= chDurSec - 1.0
            ) {
                curSt.positionSec.coerceAtMost(chDurSec)
            } else {
                rawPosInChSec
            }

            val totElSec = ((ch.startMs / 1000.0) + posInChSec).coerceAtLeast(0.0)
            val totDurSec = (totalFileMs / 1000.0).coerceAtLeast(chDurSec)
            val pct = ((totElSec / totDurSec) * 100.0).coerceIn(0.0, 100.0)

            val naturalSingleFileAdvance = !inPendingSeek &&
                mc.isPlaying &&
                idx == prevIdx + 1 &&
                rawPosInChSec < 3.5 &&
                curSt.sleepTimer.mode != SleepTimerMode.END_OF_CHAPTER
            val singleFilePauseSecs = if (naturalSingleFileAdvance) settingsStore.current.chapterPauseSeconds else 0
            if (singleFilePauseSecs > 0) {
                mc.seekTo(ch.startMs)
                val startTotEl = (ch.startMs / 1000.0).coerceAtLeast(0.0)
                val startPct = ((startTotEl / totDurSec) * 100.0).coerceIn(0.0, 100.0)
                _state.update {
                    it.copy(
                        chapterIndex = idx,
                        chapterTitle = ch.title,
                        positionSec = 0.0,
                        chapterDurationSec = chDurSec,
                        totalElapsedSec = startTotEl,
                        totalDurationSec = totDurSec,
                        overallProgressPct = startPct,
                        isAtEndOfBook = false,
                    )
                }
                startChapterTransitionPause(singleFilePauseSecs, idx)
                return
            }

            _state.update {
                it.copy(
                    chapterIndex = idx,
                    chapterTitle = ch.title,
                    positionSec = posInChSec,
                    chapterDurationSec = chDurSec,
                    totalElapsedSec = totElSec,
                    totalDurationSec = totDurSec,
                    overallProgressPct = pct,
                    isPlaying = mc.isPlaying,
                    isAtEndOfBook = if (mc.isPlaying) false else it.isAtEndOfBook,
                )
            }
            if (idx != prevIdx && mc.isPlaying) {
                persistPosition()
            }
            return
        }

        val idx = mc.currentMediaItemIndex.coerceIn(0, book.chapters.lastIndex)
        val ch = book.chapters[idx]
        val rawPosSec = (mc.currentPosition.coerceAtLeast(0L)) / 1000.0
        val durSec = (mc.duration.takeIf { it > 0L }?.div(1000.0)) ?: ch.durationSec

        if (inPendingSeek && !(idx == pendingSeekChapterIdx && abs(rawPosSec - pendingSeekTargetSec) <= 0.65)) {
            return
        }
        val posSec = if (!mc.isPlaying && idx == curSt.chapterIndex && durSec > 0.0 &&
            curSt.positionSec >= durSec - 0.5 && rawPosSec >= durSec - 1.0
        ) {
            curSt.positionSec.coerceAtMost(durSec)
        } else {
            rawPosSec
        }

        val totEl = computeTotalElapsed(book, idx, posSec)
        val totDur = curSt.totalDurationSec.takeIf { it > 0.0 } ?: book.chapters.sumOf { it.durationSec }.takeIf { it > 0.0 } ?: durSec
        val pct = if (totDur > 0.0) ((totEl / totDur) * 100.0).coerceIn(0.0, 100.0) else 0.0

        _state.update {
            it.copy(
                chapterIndex = idx,
                chapterTitle = ch.title,
                positionSec = posSec,
                chapterDurationSec = durSec,
                totalElapsedSec = totEl,
                totalDurationSec = totDur,
                overallProgressPct = pct,
                isPlaying = mc.isPlaying,
                isAtEndOfBook = if (mc.isPlaying) false else it.isAtEndOfBook,
            )
        }
    }

    private fun computeTotalElapsed(book: Audiobook, chIdx: Int, posInChapterSec: Double): Double {
        if (isSingleFileVirtualBook(book)) {
            val ch = book.chapters.getOrNull(chIdx)
            return ((ch?.startMs ?: 0L) / 1000.0) + posInChapterSec.coerceAtLeast(0.0)
        }
        var acc = 0.0
        for (i in 0 until chIdx.coerceAtMost(book.chapters.size)) {
            acc += book.chapters[i].durationSec.coerceAtLeast(0.0)
        }
        return acc + posInChapterSec.coerceAtLeast(0.0)
    }

    fun persistPosition(bookmarkLabel: String = "") {
        val st = _state.value
        val book = st.currentBook ?: return
        lastAutoSaveMs = System.currentTimeMillis()
        scope.launch {
            val saved = bookmarkRepository.savePosition(
                book = book,
                chapterIndex = st.chapterIndex,
                chapterTitle = st.chapterTitle.ifBlank { "Chapter ${st.chapterIndex + 1}" },
                positionSec = st.positionSec,
                totalElapsedSec = st.totalElapsedSec,
                totalDurationSec = st.totalDurationSec,
                playbackRate = st.playbackRate,
                sleepTimerMinutes = st.sleepTimer.startedMinutes,
                bookmarkLabel = bookmarkLabel,
            )
            withContext(Dispatchers.Main.immediate) {
                val pctStr = String.format("%.1f", saved.progressPct)
                val syncTag = if (saved.dirtyForSync) "Offline" else "WebDAV ✓"
                val statusMsg = when {
                    bookmarkLabel.isNotBlank() -> "Bookmark saved (${saved.bookmarks.size}/10) • Ch.${st.chapterIndex + 1} @ ${formatHms(st.positionSec)}"
                    st.isAtEndOfBook -> "✓ End of Book (100%) • $syncTag"
                    else -> "$syncTag Ch.${st.chapterIndex + 1} @ ${formatHms(st.positionSec)} ($pctStr%)"
                }
                _state.update {
                    it.copy(
                        bookmarks = saved.bookmarks,
                        saveStatusText = statusMsg,
                    )
                }
            }
        }
    }

    fun updateBookmarkSyncState(status: BookmarkSyncStatus?) {
        _state.update { it.copy(bookmarkSync = status) }
    }

    fun dismissMoonAheadBanner() {
        _state.update { it.copy(moonAheadDismissed = true) }
    }

    fun setBookmarkSyncBusy(busy: Boolean) {
        _state.update { it.copy(bookmarkSyncBusy = busy) }
    }

    fun setBookmarkSyncFeedback(message: String?, isError: Boolean = false) {
        _state.update {
            it.copy(
                bookmarkSyncFeedback = message,
                bookmarkSyncFeedbackIsError = isError,
            )
        }
    }

    fun applySyncedAudioPosition(chapterIndex: Int, positionSec: Double, statusMsg: String) {
        val wasPlaying = controller?.isPlaying == true
        jumpToChapter(chapterIndex, positionSec, autoPlay = wasPlaying, recordUndo = false)
        _state.update {
            it.copy(
                saveStatusText = statusMsg,
                moonAheadDismissed = true,
                bookmarkSyncFeedback = statusMsg,
                bookmarkSyncFeedbackIsError = false,
            )
        }
    }

    fun closeBookIfMatching(bookId: String, webdavKey: String = "") {
        val cur = _state.value.currentBook ?: return
        val matches = (bookId.isNotBlank() && cur.id == bookId) ||
            (webdavKey.isNotBlank() && cur.webdavKey == webdavKey)
        if (!matches) return
        openBookJob?.cancel()
        sceneSyncJob?.cancel()
        cancelChapterTransitionPause()
        cancelSleepTimer()
        controller?.let { mc ->
            mc.playWhenReady = false
            mc.pause()
            mc.stop()
            mc.clearMediaItems()
        }
        _state.value = PlayerUiState(
            volumeBoostDb = settingsStore.current.volumeBoostDb,
            skipSilence = settingsStore.current.skipSilence,
            chapterPauseSeconds = settingsStore.current.chapterPauseSeconds,
        )
    }

    fun release() {
        cancelChapterTransitionPause()
        sceneSyncJob?.cancel()
        progressTickJob?.cancel()
        sleepTimerJob?.cancel()
        postSleepGraceJob?.cancel()
        shakeDetector.stop()
        controller?.removeListener(playerListener)
        controller?.release()
        controller = null
    }
}
