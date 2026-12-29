package com.mylibrary.audiobook.player

import android.app.PendingIntent
import android.content.Intent
import android.media.audiofx.LoudnessEnhancer
import android.net.Uri
import android.os.Bundle
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import com.mylibrary.audiobook.MainActivity
import com.mylibrary.audiobook.MyLibraryAudioApp
import com.mylibrary.audiobook.data.Audiobook
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.util.concurrent.ConcurrentHashMap

/**
 * Foreground Media3 MediaLibraryService providing:
 * - Uninterrupted background audiobook playback & lock-screen/notification controls
 * - Optional Bluetooth/headset/car Next/Prev button override to +30s / -15s seek
 * - Live Volume Boost (LoudnessEnhancer) and Skip Silence audio processing
 * - Android Auto browse tree (Continue Listening, Offline Downloads, NAS Library)
 */
@OptIn(UnstableApi::class)
class PlaybackService : MediaLibraryService() {

    private var mediaLibrarySession: MediaLibrarySession? = null
    private var exoPlayer: ExoPlayer? = null
    private var loudnessEnhancer: LoudnessEnhancer? = null
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val autoBookCache = ConcurrentHashMap<String, Audiobook>()

    override fun onCreate() {
        super.onCreate()
        val app = applicationContext as? MyLibraryAudioApp

        val audioAttributes = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA)
            .setContentType(C.AUDIO_CONTENT_TYPE_SPEECH)
            .build()

        val rawPlayer = ExoPlayer.Builder(this)
            .setAudioAttributes(audioAttributes, /* handleAudioFocus = */ true)
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_LOCAL)
            .setSeekBackIncrementMs(15_000L)
            .setSeekForwardIncrementMs(30_000L)
            .build()

        exoPlayer = rawPlayer

        // Apply saved Volume Boost & Skip Silence immediately on creation and whenever audio session changes
        rawPlayer.addListener(object : Player.Listener {
            override fun onAudioSessionIdChanged(audioSessionId: Int) {
                val s = app?.settingsStore?.current ?: return
                applyAudioEnhancements(s.volumeBoostDb, s.skipSilence)
            }
        })
        app?.settingsStore?.current?.let { s ->
            applyAudioEnhancements(s.volumeBoostDb, s.skipSilence)
        }

        // ForwardingPlayer maps Bluetooth/car/lock-screen Next/Prev to +30s/-15s when enabled
        val wrappedPlayer = object : ForwardingPlayer(rawPlayer) {
            private fun shouldSeekInsteadOfTrack(): Boolean =
                app?.settingsStore?.current?.bluetoothSkipSeeksInsteadOfChapter ?: true

            override fun getAvailableCommands(): Player.Commands {
                val base = super.getAvailableCommands()
                return if (shouldSeekInsteadOfTrack()) {
                    base.buildUpon()
                        .add(Player.COMMAND_SEEK_TO_NEXT)
                        .add(Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM)
                        .add(Player.COMMAND_SEEK_TO_PREVIOUS)
                        .add(Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM)
                        .add(Player.COMMAND_SEEK_BACK)
                        .add(Player.COMMAND_SEEK_FORWARD)
                        .build()
                } else {
                    base
                }
            }

            override fun isCommandAvailable(command: Int): Boolean {
                if (shouldSeekInsteadOfTrack() && command in setOf(
                        Player.COMMAND_SEEK_TO_NEXT,
                        Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM,
                        Player.COMMAND_SEEK_TO_PREVIOUS,
                        Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM,
                    )
                ) {
                    return true
                }
                return super.isCommandAvailable(command)
            }

            override fun seekToNext() {
                if (shouldSeekInsteadOfTrack()) seekForward() else super.seekToNext()
            }

            override fun seekToNextMediaItem() {
                if (shouldSeekInsteadOfTrack()) seekForward() else super.seekToNextMediaItem()
            }

            override fun seekToPrevious() {
                if (shouldSeekInsteadOfTrack()) seekBack() else super.seekToPrevious()
            }

            override fun seekToPreviousMediaItem() {
                if (shouldSeekInsteadOfTrack()) seekBack() else super.seekToPreviousMediaItem()
            }
        }

        val openAppIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                putExtra(MainActivity.EXTRA_OPEN_NOW_PLAYING, true)
            },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val callback = object : MediaLibrarySession.Callback {
            override fun onConnect(
                session: MediaSession,
                controller: MediaSession.ControllerInfo,
            ): MediaSession.ConnectionResult {
                val base = super.onConnect(session, controller)
                val cmds = base.availableSessionCommands.buildUpon()
                    .add(SessionCommand(CMD_SET_AUDIO_ENHANCEMENTS, Bundle.EMPTY))
                    .build()
                return MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                    .setAvailableSessionCommands(cmds)
                    .setAvailablePlayerCommands(base.availablePlayerCommands)
                    .build()
            }

            override fun onCustomCommand(
                session: MediaSession,
                controller: MediaSession.ControllerInfo,
                customCommand: SessionCommand,
                args: Bundle,
            ): ListenableFuture<SessionResult> {
                if (customCommand.customAction == CMD_SET_AUDIO_ENHANCEMENTS) {
                    val boostDb = args.getInt(ARG_VOLUME_BOOST_DB, 0)
                    val skipSilence = args.getBoolean(ARG_SKIP_SILENCE, false)
                    applyAudioEnhancements(boostDb, skipSilence)
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
                return super.onCustomCommand(session, controller, customCommand, args)
            }

            override fun onGetLibraryRoot(
                session: MediaLibrarySession,
                browser: MediaSession.ControllerInfo,
                params: LibraryParams?,
            ): ListenableFuture<LibraryResult<MediaItem>> {
                val root = MediaItem.Builder()
                    .setMediaId(NODE_ROOT)
                    .setMediaMetadata(
                        MediaMetadata.Builder()
                            .setTitle("MyLibrary Audio")
                            .setIsBrowsable(true)
                            .setIsPlayable(false)
                            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED)
                            .build()
                    )
                    .build()
                return Futures.immediateFuture(LibraryResult.ofItem(root, params))
            }

            override fun onGetChildren(
                session: MediaLibrarySession,
                browser: MediaSession.ControllerInfo,
                parentId: String,
                page: Int,
                pageSize: Int,
                params: LibraryParams?,
            ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> {
                if (parentId == NODE_ROOT) {
                    val folders = ImmutableList.of(
                        browsableFolder(NODE_CONTINUE, "Continue Listening"),
                        browsableFolder(NODE_DOWNLOADS, "Offline Downloads"),
                        browsableFolder(NODE_LIBRARY, "NAS Library"),
                    )
                    return Futures.immediateFuture(LibraryResult.ofItemList(folders, params))
                }

                val future = SettableFuture.create<LibraryResult<ImmutableList<MediaItem>>>()
                serviceScope.launch {
                    try {
                        val books = loadBooksForNode(app, parentId)
                        books.forEach { autoBookCache[it.id] = it }
                        val items = ImmutableList.copyOf(books.map { bookToPlayableItem(it) })
                        future.set(LibraryResult.ofItemList(items, params))
                    } catch (_: Throwable) {
                        future.set(LibraryResult.ofItemList(ImmutableList.of(), params))
                    }
                }
                return future
            }

            override fun onGetItem(
                session: MediaLibrarySession,
                browser: MediaSession.ControllerInfo,
                mediaId: String,
            ): ListenableFuture<LibraryResult<MediaItem>> {
                val bookId = mediaId.removePrefix(BOOK_MEDIA_PREFIX)
                val cached = autoBookCache[bookId]
                return if (cached != null) {
                    Futures.immediateFuture(LibraryResult.ofItem(bookToPlayableItem(cached), null))
                } else {
                    Futures.immediateFuture(LibraryResult.ofError(LibraryResult.RESULT_ERROR_BAD_VALUE))
                }
            }

            override fun onAddMediaItems(
                mediaSession: MediaSession,
                controller: MediaSession.ControllerInfo,
                mediaItems: MutableList<MediaItem>,
            ): ListenableFuture<MutableList<MediaItem>> {
                val first = mediaItems.firstOrNull()
                if (first != null && first.mediaId.startsWith(BOOK_MEDIA_PREFIX) && app != null) {
                    val bookId = first.mediaId.removePrefix(BOOK_MEDIA_PREFIX)
                    serviceScope.launch {
                        val cached = autoBookCache[bookId]
                        val target = when {
                            cached != null && cached.chapters.isNotEmpty() -> cached
                            else -> app.apiClient.fetchAudiobookDetail(bookId).getOrNull() ?: cached
                        }
                        if (target != null && target.chapters.isNotEmpty()) {
                            app.playerController.openAudiobook(target, autoPlay = true)
                        }
                    }
                    return Futures.immediateFuture(mutableListOf())
                }
                return super.onAddMediaItems(mediaSession, controller, mediaItems)
            }
        }

        mediaLibrarySession = MediaLibrarySession.Builder(this, wrappedPlayer, callback)
            .setSessionActivity(openAppIntent)
            .build()
    }

    private suspend fun loadBooksForNode(app: MyLibraryAudioApp?, nodeId: String): List<Audiobook> {
        if (app == null) return emptyList()
        val curSettings = app.settingsStore.current
        val localBms = app.bookmarkRepository.loadAllLocal()
        val offline = (app.downloader.listDownloadedBooks(localBms) +
            app.localScanner.scanLocalDownloads(localBms))
            .filterNot { curSettings.isBookHidden(it) }

        return when (nodeId) {
            NODE_DOWNLOADS -> offline
            NODE_CONTINUE -> {
                val fromOffline = offline.filter {
                    val bm = it.bookmarkState
                    bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
                }
                val fromNas = app.apiClient.fetchAudiobookList(sort = "recent", page = 1, perPage = 40)
                    .getOrNull()?.first.orEmpty()
                    .map { b ->
                        val merged = com.mylibrary.audiobook.data.mergeBookmarkStates(localBms[b.webdavKey], b.bookmarkState)
                        b.copy(bookmarkState = merged)
                    }
                    .filter {
                        val bm = it.bookmarkState
                        bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
                    }
                (fromOffline + fromNas)
                    .distinctBy { it.webdavKey }
                    .sortedByDescending { it.bookmarkState?.updatedEpoch ?: 0.0 }
                    .take(25)
            }
            NODE_LIBRARY -> {
                app.apiClient.fetchAudiobookList(sort = "recent", page = 1, perPage = 50)
                    .getOrNull()?.first.orEmpty()
                    .ifEmpty { offline }
            }
            else -> emptyList()
        }
    }

    private fun browsableFolder(id: String, title: String): MediaItem =
        MediaItem.Builder()
            .setMediaId(id)
            .setMediaMetadata(
                MediaMetadata.Builder()
                    .setTitle(title)
                    .setIsBrowsable(true)
                    .setIsPlayable(false)
                    .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_AUDIO_BOOKS)
                    .build()
            )
            .build()

    private fun bookToPlayableItem(book: Audiobook): MediaItem =
        MediaItem.Builder()
            .setMediaId("$BOOK_MEDIA_PREFIX${book.id}")
            .setMediaMetadata(
                MediaMetadata.Builder()
                    .setTitle(book.title)
                    .setArtist(book.authors.ifBlank { "Audiobook" })
                    .setSubtitle(
                        book.bookmarkState?.takeIf { it.progressPct > 0.1 }?.let {
                            "Ch.${it.chapterIndex + 1} • ${String.format("%.0f%%", it.progressPct)}"
                        } ?: book.authors
                    )
                    .apply {
                        if (!book.coverUrl.isNullOrBlank()) {
                            setArtworkUri(Uri.parse(book.coverUrl))
                        }
                    }
                    .setIsBrowsable(false)
                    .setIsPlayable(true)
                    .setMediaType(MediaMetadata.MEDIA_TYPE_AUDIO_BOOK)
                    .build()
            )
            .build()

    private fun applyAudioEnhancements(volumeBoostDb: Int, skipSilence: Boolean) {
        val player = exoPlayer ?: return
        runCatching {
            player.skipSilenceEnabled = skipSilence
        }
        val clampedDb = volumeBoostDb.coerceIn(0, 12)
        runCatching {
            val sessionId = player.audioSessionId
            if (sessionId == C.AUDIO_SESSION_ID_UNSET || sessionId == 0) return
            if (loudnessEnhancer == null) {
                loudnessEnhancer = LoudnessEnhancer(sessionId)
            }
            loudnessEnhancer?.setTargetGain(clampedDb * 100)
            loudnessEnhancer?.enabled = clampedDb > 0
        }
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaLibrarySession? =
        mediaLibrarySession

    override fun onTaskRemoved(rootIntent: Intent?) {
        val player = mediaLibrarySession?.player
        if (player == null || !player.playWhenReady || player.mediaItemCount == 0) {
            stopSelf()
        }
    }

    override fun onDestroy() {
        serviceScope.cancel()
        runCatching { loudnessEnhancer?.release() }
        loudnessEnhancer = null
        mediaLibrarySession?.run {
            exoPlayer?.release()
            release()
        }
        exoPlayer = null
        mediaLibrarySession = null
        super.onDestroy()
    }

    companion object {
        const val CMD_SET_AUDIO_ENHANCEMENTS = "com.mylibrary.audiobook.SET_AUDIO_ENHANCEMENTS"
        const val ARG_VOLUME_BOOST_DB = "volume_boost_db"
        const val ARG_SKIP_SILENCE = "skip_silence"

        private const val NODE_ROOT = "root"
        private const val NODE_CONTINUE = "node_continue"
        private const val NODE_DOWNLOADS = "node_downloads"
        private const val NODE_LIBRARY = "node_library"
        private const val BOOK_MEDIA_PREFIX = "book:"
    }
}
