package com.mylibrary.audiobook.player

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Bundle
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionToken
import com.mylibrary.audiobook.data.Audiobook
import com.mylibrary.audiobook.data.BookmarkPin
import com.mylibrary.audiobook.data.BookmarkRepository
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
    val playbackRate: Float = 1.0f,
    val volumeBoostDb: Int = 0,
    val skipSilence: Boolean = false,
    val bookmarks: List<BookmarkPin> = emptyList(),
    val sleepTimer: SleepTimerState = SleepTimerState(),
    val undoJump: JumpUndoSnapshot? = null,
    val saveStatusText: String = "Auto-saving position",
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
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private var controller: MediaController? = null
    private var progressTickJob: Job? = null
    private var sleepTimerJob: Job? = null
    private var postSleepGraceJob: Job? = null
    private var undoClearJob: Job? = null
    private var postSleepGraceUntilMs: Long = 0L
    private var lastAutoSaveMs: Long = 0L
    private var lastPausedAtMs: Long = 0L
    private var lastWidgetPushMs: Long = 0L
    private var singleFileVirtualMode: Boolean = false
    private var virtualEndOfChapterIdx: Int = -1

    private val shakeDetector = ShakeDetector(context = context) {
        scope.launch(Dispatchers.Main.immediate) {
            handlePhoneShake()
        }
    }

    private val _state = MutableStateFlow(PlayerUiState())
    val state: StateFlow<PlayerUiState> = _state.asStateFlow()

    val supportedSpeeds = listOf(0.75f, 0.9f, 1.0f, 1.15f, 1.25f, 1.5f, 1.75f, 2.0f)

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
            chapterLine = "Ch.${st.chapterIndex + 1}/${book.chapters.size}: ${st.chapterTitle}",
            positionSec = st.positionSec,
            chapterDurSec = st.chapterDurationSec,
            overallPct = st.overallProgressPct,
            isPlaying = st.isPlaying,
            sleepTag = sleepTag,
        )
    }

    private val playerListener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            _state.update { it.copy(isPlaying = isPlaying) }
            if (!isPlaying && _state.value.currentBook != null) {
                lastPausedAtMs = System.currentTimeMillis()
                persistPosition()
            }
            pushWidgetUpdate(force = true)
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            _state.update { it.copy(isBuffering = playbackState == Player.STATE_BUFFERING) }
            if (playbackState == Player.STATE_ENDED && _state.value.currentBook != null) {
                if (_state.value.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) {
                    cancelSleepTimer(note = "💤 Stopped at End of Chapter (Position & Bookmark Saved)")
                    persistPosition("💤 Sleep Timer Stopped (End of Chapter)")
                } else {
                    persistPosition()
                }
            }
        }

        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            val st = _state.value
            val mc = controller ?: return
            if (!singleFileVirtualMode &&
                reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO &&
                st.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER
            ) {
                mc.pause()
                cancelSleepTimer(note = "💤 Stopped at End of Chapter (Position & Bookmark Saved)")
                persistPosition("💤 Sleep Timer Stopped (End of Chapter)")
                startPostSleepShakeGraceWindow()
                syncPositionFromPlayer()
                return
            }
            syncPositionFromPlayer()
            persistPosition()
        }
    }

    fun openAudiobook(book: Audiobook, autoPlay: Boolean = true) {
        if (book.chapters.isEmpty()) return
        scope.launch {
            val mc = ensureConnected()
            val mergedBm = bookmarkRepository.resolveMergedState(book.webdavKey, book.bookmarkState)
            val resumeChapter = (mergedBm?.chapterIndex ?: 0).coerceIn(0, book.chapters.lastIndex)
            val resumePosInChapterMs = ((mergedBm?.positionSec ?: 0.0) * 1000.0).toLong().coerceAtLeast(0L)
            val rate = (mergedBm?.playbackRate ?: 1.0f).coerceIn(0.5f, 3.0f)
            val totalDur = if (book.totalDurationSec > 0.0) book.totalDurationSec else book.chapters.sumOf { it.durationSec }

            singleFileVirtualMode = isSingleFileVirtualBook(book)
            virtualEndOfChapterIdx = -1

            if (singleFileVirtualMode) {
                val targetCh = book.chapters[resumeChapter]
                val filePosMs = (targetCh.startMs + resumePosInChapterMs).coerceAtLeast(0L)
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
                mc.setMediaItems(mediaItems, resumeChapter, resumePosInChapterMs)
            }

            mc.playbackParameters = PlaybackParameters(rate)
            mc.prepare()
            if (autoPlay) mc.play()

            val activeCh = book.chapters[resumeChapter]
            val totEl = computeTotalElapsed(book, resumeChapter, resumePosInChapterMs / 1000.0)
            val pct = if (totalDur > 0) ((totEl / totalDur) * 100.0).coerceIn(0.0, 100.0) else 0.0

            _state.value = PlayerUiState(
                currentBook = book.copy(bookmarkState = mergedBm),
                chapterIndex = resumeChapter,
                chapterTitle = activeCh.title,
                positionSec = resumePosInChapterMs / 1000.0,
                chapterDurationSec = activeCh.durationSec,
                totalElapsedSec = totEl,
                totalDurationSec = totalDur,
                overallProgressPct = pct,
                isPlaying = autoPlay,
                playbackRate = rate,
                volumeBoostDb = settingsStore.current.volumeBoostDb,
                skipSilence = settingsStore.current.skipSilence,
                bookmarks = mergedBm?.bookmarks ?: emptyList(),
                sleepTimer = SleepTimerState(startedMinutes = mergedBm?.sleepTimerMinutes ?: 30),
                saveStatusText = if (mergedBm != null) {
                    "Resumed Ch.${resumeChapter + 1} @ ${formatHms(resumePosInChapterMs / 1000.0)}"
                } else "Auto-saving position",
            )
            lastAutoSaveMs = System.currentTimeMillis()
            lastPausedAtMs = 0L
            pushWidgetUpdate(force = true)
        }
    }

    fun togglePlayPause() {
        val mc = controller ?: return
        if (_state.value.currentBook == null) return
        if (mc.isPlaying) {
            lastPausedAtMs = System.currentTimeMillis()
            mc.pause()
            persistPosition()
            pushWidgetUpdate(force = true)
        } else {
            mc.volume = 1.0f
            val rewindSec = computeSmartAutoRewindSec()
            if (rewindSec > 0) {
                val targetMs = (mc.currentPosition - rewindSec * 1000L).coerceAtLeast(0L)
                mc.seekTo(targetMs)
                syncPositionFromPlayer()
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
            persistPosition("Before Jump")
        }
    }

    fun undoLastJump() {
        val snap = _state.value.undoJump ?: return
        undoClearJob?.cancel()
        _state.update { it.copy(undoJump = null) }
        jumpToChapter(snap.chapterIndex, snap.positionSec, autoPlay = true, recordUndo = false)
        _state.update {
            it.copy(saveStatusText = "Restored Ch.${snap.chapterIndex + 1} @ ${formatHms(snap.positionSec)}")
        }
    }

    fun dismissUndoJump() {
        undoClearJob?.cancel()
        _state.update { it.copy(undoJump = null) }
    }

    fun seekRelative(deltaSec: Int) {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        if (singleFileVirtualMode) {
            val totalMs = mc.duration.takeIf { it > 0L } ?: ((_state.value.totalDurationSec * 1000.0).toLong().coerceAtLeast(1L))
            val targetMs = (mc.currentPosition + deltaSec * 1000L).coerceIn(0L, totalMs)
            mc.seekTo(targetMs)
        } else {
            val durMs = mc.duration.takeIf { it > 0 } ?: ((_state.value.chapterDurationSec * 1000).toLong().coerceAtLeast(1L))
            val targetMs = (mc.currentPosition + deltaSec * 1000L).coerceIn(0L, durMs)
            mc.seekTo(targetMs)
        }
        syncPositionFromPlayer()
        persistPosition()
        pushWidgetUpdate(force = true)
    }

    fun seekToSec(targetSecInChapter: Double) {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        recordJumpOrigin(isCrossChapter = false, deltaSec = targetSecInChapter - _state.value.positionSec)
        val offsetMs = (targetSecInChapter * 1000.0).toLong().coerceAtLeast(0L)
        if (singleFileVirtualMode) {
            val ch = book.chapters.getOrNull(_state.value.chapterIndex) ?: return
            mc.seekTo((ch.startMs + offsetMs).coerceAtLeast(0L))
        } else {
            mc.seekTo(offsetMs)
        }
        syncPositionFromPlayer()
        persistPosition()
        pushWidgetUpdate(force = true)
    }

    /** Matches MyLibrary web: restarts chapter if >10s into current chapter, else goes to previous chapter. */
    fun prevChapter() {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        if (singleFileVirtualMode) {
            val idx = _state.value.chapterIndex.coerceIn(0, book.chapters.lastIndex)
            val ch = book.chapters[idx]
            val posInChMs = (mc.currentPosition - ch.startMs).coerceAtLeast(0L)
            if (posInChMs > 10_000L) {
                recordJumpOrigin(isCrossChapter = false, deltaSec = -(posInChMs / 1000.0))
                mc.seekTo(ch.startMs)
            } else {
                recordJumpOrigin(isCrossChapter = true, deltaSec = 0.0)
                val prevIdx = (idx - 1).coerceAtLeast(0)
                mc.seekTo(book.chapters[prevIdx].startMs)
                if (!mc.isPlaying) mc.play()
            }
            syncPositionFromPlayer()
            persistPosition()
            pushWidgetUpdate(force = true)
            return
        }
        if (mc.currentPosition > 10_000L) {
            recordJumpOrigin(isCrossChapter = false, deltaSec = -(mc.currentPosition / 1000.0))
            mc.seekTo(0L)
            syncPositionFromPlayer()
            persistPosition()
            pushWidgetUpdate(force = true)
            return
        }
        val prevIdx = (mc.currentMediaItemIndex - 1).coerceAtLeast(0)
        if (prevIdx != mc.currentMediaItemIndex) {
            recordJumpOrigin(isCrossChapter = true, deltaSec = 0.0)
            mc.seekTo(prevIdx, 0L)
            if (!mc.isPlaying) mc.play()
            syncPositionFromPlayer()
            persistPosition()
            pushWidgetUpdate(force = true)
        } else {
            mc.seekTo(0L)
        }
    }

    fun nextChapter() {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        if (singleFileVirtualMode) {
            val nextIdx = _state.value.chapterIndex + 1
            if (nextIdx < book.chapters.size) {
                recordJumpOrigin(isCrossChapter = true, deltaSec = 0.0)
                mc.seekTo(book.chapters[nextIdx].startMs)
                if (!mc.isPlaying) mc.play()
                syncPositionFromPlayer()
                persistPosition()
                pushWidgetUpdate(force = true)
            }
            return
        }
        val nextIdx = mc.currentMediaItemIndex + 1
        if (nextIdx < book.chapters.size) {
            recordJumpOrigin(isCrossChapter = true, deltaSec = 0.0)
            mc.seekTo(nextIdx, 0L)
            if (!mc.isPlaying) mc.play()
            syncPositionFromPlayer()
            persistPosition()
            pushWidgetUpdate(force = true)
        }
    }

    fun jumpToChapter(
        chapterIndex: Int,
        startSec: Double = 0.0,
        autoPlay: Boolean = true,
        recordUndo: Boolean = true,
    ) {
        val mc = controller ?: return
        val book = _state.value.currentBook ?: return
        val clamped = chapterIndex.coerceIn(0, book.chapters.lastIndex)
        if (recordUndo) {
            val isCross = clamped != _state.value.chapterIndex
            recordJumpOrigin(isCrossChapter = isCross, deltaSec = startSec - _state.value.positionSec)
        }
        mc.volume = 1.0f
        val offsetMs = (startSec * 1000.0).toLong().coerceAtLeast(0L)
        if (singleFileVirtualMode) {
            val ch = book.chapters[clamped]
            mc.seekTo((ch.startMs + offsetMs).coerceAtLeast(0L))
            if (_state.value.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) {
                virtualEndOfChapterIdx = clamped
            }
        } else {
            mc.seekTo(clamped, offsetMs)
        }
        if (autoPlay) mc.play()
        syncPositionFromPlayer()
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
        jumpToChapter(pin.chapterIndex, pin.positionSec, autoPlay = true)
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
        controller?.let { if (!it.isPlaying) it.play() }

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

        if (singleFileVirtualMode) {
            val filePosMs = mc.currentPosition.coerceAtLeast(0L)
            val totalFileMs = mc.duration.takeIf { it > 0L } ?: ((book.totalDurationSec * 1000.0).toLong().coerceAtLeast(1L))
            val prevIdx = _state.value.chapterIndex
            val idx = findVirtualChapterIndex(book, filePosMs)
            val ch = book.chapters[idx]

            // Check single-file virtual "End of Chapter" sleep timer boundary
            if (_state.value.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER &&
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
            val posInChSec = ((filePosMs - ch.startMs).coerceAtLeast(0L)) / 1000.0
            val chDurSec = ((chEndMs - ch.startMs).coerceAtLeast(1000L)) / 1000.0
            val totElSec = filePosMs / 1000.0
            val totDurSec = (totalFileMs / 1000.0).coerceAtLeast(chDurSec)
            val pct = ((totElSec / totDurSec) * 100.0).coerceIn(0.0, 100.0)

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
                )
            }
            if (idx != prevIdx && mc.isPlaying) {
                persistPosition()
            }
            return
        }

        val idx = mc.currentMediaItemIndex.coerceIn(0, book.chapters.lastIndex)
        val ch = book.chapters[idx]
        val posSec = (mc.currentPosition.coerceAtLeast(0L)) / 1000.0
        val durSec = (mc.duration.takeIf { it > 0L }?.div(1000.0)) ?: ch.durationSec
        val totEl = computeTotalElapsed(book, idx, posSec)
        val totDur = _state.value.totalDurationSec.takeIf { it > 0.0 } ?: book.chapters.sumOf { it.durationSec }.takeIf { it > 0.0 } ?: durSec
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
                val statusMsg = if (bookmarkLabel.isNotBlank()) {
                    "Bookmark saved (${saved.bookmarks.size}/10) • Ch.${st.chapterIndex + 1} @ ${formatHms(st.positionSec)}"
                } else {
                    "$syncTag Ch.${st.chapterIndex + 1} @ ${formatHms(st.positionSec)} ($pctStr%)"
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

    fun release() {
        progressTickJob?.cancel()
        sleepTimerJob?.cancel()
        postSleepGraceJob?.cancel()
        shakeDetector.stop()
        controller?.removeListener(playerListener)
        controller?.release()
        controller = null
    }
}
