package com.mylibrary.audiobook.data

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

/**
 * Local-first Bookmark & Listening Position Repository with two-way WebDAV sync
 * (`U:\webdav\Apps\Audiobooks` -> `/common/webdav/Apps/Audiobooks/<bookKey>.json`)
 * plus automatic MyLibrary API mirror for streamed/downloaded MyLibrary books.
 */
class BookmarkRepository(
    context: Context,
    private val settingsStore: SettingsStore,
    val webDavClient: WebDavBookmarkClient,
    private val apiClient: MyLibraryApiClient,
) {
    private val localDir = File(context.filesDir, "bookmarks").apply { mkdirs() }

    private val _lastSyncStatus = MutableStateFlow("Ready")
    val lastSyncStatus: StateFlow<String> = _lastSyncStatus.asStateFlow()

    private fun fileForKey(bookKey: String): File {
        val safe = bookKey.replace(Regex("[^a-zA-Z0-9._-]+"), "_").ifBlank { "book" }
        return File(localDir, "$safe.json")
    }

    fun loadLocal(bookKey: String): BookmarkState? {
        val f = fileForKey(bookKey)
        if (!f.exists()) return null
        return try {
            val obj = JSONObject(f.readText(Charsets.UTF_8))
            BookmarkState.fromJson(obj, fallbackKey = bookKey).copy(
                dirtyForSync = obj.optBoolean("_dirty_for_sync", false)
            )
        } catch (_: Exception) {
            null
        }
    }

    fun loadAllLocal(): Map<String, BookmarkState> {
        val map = mutableMapOf<String, BookmarkState>()
        localDir.listFiles()?.forEach { f ->
            if (f.isFile && f.name.endsWith(".json")) {
                val key = f.name.removeSuffix(".json")
                loadLocal(key)?.let { map[key] = it }
            }
        }
        return map
    }

    private fun saveLocal(state: BookmarkState) {
        val f = fileForKey(state.bookKey)
        val json = state.toJson().apply {
            put("_dirty_for_sync", state.dirtyForSync)
        }
        val tmp = File(localDir, "${f.name}.tmp")
        tmp.writeText(json.toString(2), Charsets.UTF_8)
        tmp.renameTo(f)
    }

    /**
     * Load the best merged bookmark state across Local, Server-provided state, and WebDAV.
     */
    suspend fun resolveMergedState(
        bookKey: String,
        serverState: BookmarkState? = null,
    ): BookmarkState? = withContext(Dispatchers.IO) {
        val local = loadLocal(bookKey)
        var merged = mergeBookmarkStates(local, serverState)
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            val remoteRes = webDavClient.fetchBookmark(bookKey)
            remoteRes.onSuccess { remote ->
                if (remote != null) {
                    merged = mergeBookmarkStates(merged, remote)
                    _lastSyncStatus.value = "Synced from WebDAV (${nowTimestampStr().substringAfter(' ')})"
                }
            }
        }
        merged?.let { saveLocal(it.copy(dirtyForSync = local?.dirtyForSync == true && it.updatedEpoch == local.updatedEpoch)) }
        merged
    }

    /**
     * Persist listening position and/or add a bookmark pin immediately to local disk,
     * then sync to WebDAV (`/Apps/Audiobooks/<bookKey>.json`) and MyLibrary API.
     */
    suspend fun savePosition(
        book: Audiobook,
        chapterIndex: Int,
        chapterTitle: String,
        positionSec: Double,
        totalElapsedSec: Double,
        totalDurationSec: Double,
        playbackRate: Float,
        sleepTimerMinutes: Int,
        bookmarkLabel: String = "",
    ): BookmarkState = withContext(Dispatchers.IO) {
        val existing = loadLocal(book.webdavKey) ?: book.bookmarkState
        val pins = (existing?.bookmarks ?: emptyList()).toMutableList()
        val nowEpoch = System.currentTimeMillis() / 1000.0
        val cleanPos = positionSec.coerceAtLeast(0.0)
        val cleanDur = if (totalDurationSec > 0.0) totalDurationSec else (existing?.totalDurationSec ?: 0.0)
        val pct = if (cleanDur > 0.0) ((totalElapsedSec / cleanDur) * 100.0).coerceIn(0.0, 100.0) else (existing?.progressPct ?: 0.0)

        if (bookmarkLabel.isNotBlank()) {
            pins.add(
                0,
                BookmarkPin(
                    id = "bm_${System.currentTimeMillis()}",
                    label = bookmarkLabel.take(200),
                    chapterIndex = chapterIndex,
                    chapterTitle = chapterTitle.take(250),
                    positionSec = cleanPos,
                    formattedPosition = formatHms(cleanPos),
                    createdAt = nowTimestampStr(),
                    totalElapsedSec = totalElapsedSec.coerceAtLeast(0.0),
                    progressPct = pct,
                )
            )
        }
        val cappedPins = pins
            .sortedWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })
            .take(MAX_BOOKMARKS_PER_BOOK)

        val state = BookmarkState(
            bookKey = book.webdavKey,
            catalogItemId = if (book.source != AudiobookSource.LOCAL_DOWNLOADS) book.id else (existing?.catalogItemId ?: ""),
            title = book.title,
            authors = book.authors,
            filePath = book.dirPath,
            chapterIndex = chapterIndex,
            chapterTitle = chapterTitle,
            positionSec = cleanPos,
            totalElapsedSec = totalElapsedSec.coerceAtLeast(0.0),
            totalDurationSec = cleanDur,
            progressPct = pct,
            playbackRate = playbackRate,
            sleepTimerMinutes = sleepTimerMinutes,
            bookmarks = cappedPins,
            deletedBookmarkIds = existing?.deletedBookmarkIds ?: emptyList(),
            isFinished = if (pct >= 98.5) true else (existing?.isFinished == true && pct >= 95.0),
            updatedEpoch = nowEpoch,
            dirtyForSync = true,
        )
        saveLocal(state)

        var webDavOk = false
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            webDavClient.pushBookmark(state).onSuccess {
                webDavOk = true
                saveLocal(state.copy(dirtyForSync = false))
                _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
            }.onFailure { err ->
                _lastSyncStatus.value = "Saved offline (WebDAV queued: ${err.message?.take(40)})"
            }
        }
        if (state.catalogItemId.isNotBlank()) {
            apiClient.postPositionToServer(state, bookmarkLabel)
        }
        state.copy(dirtyForSync = !webDavOk)
    }

    suspend fun deleteBookmarkPin(book: Audiobook, bookmarkId: String): BookmarkState? =
        withContext(Dispatchers.IO) {
            val existing = loadLocal(book.webdavKey) ?: book.bookmarkState ?: return@withContext null
            val nextPins = existing.bookmarks.filterNot { it.id == bookmarkId }
            val nextDeleted = (existing.deletedBookmarkIds + bookmarkId).distinct().takeLast(100)
            val updated = existing.copy(
                bookmarks = nextPins,
                deletedBookmarkIds = nextDeleted,
                updatedEpoch = System.currentTimeMillis() / 1000.0,
                dirtyForSync = true,
            )
            saveLocal(updated)
            if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
                webDavClient.pushBookmark(updated).onSuccess {
                    saveLocal(updated.copy(dirtyForSync = false))
                    _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
                }
            }
            if (updated.catalogItemId.isNotBlank()) {
                apiClient.deleteBookmarkOnServer(updated.catalogItemId, bookmarkId)
            }
            updated
        }

    /**
     * Full two-way WebDAV sync: pushes all dirty local bookmarks & pulls/merges all remote JSON files.
     */
    suspend fun syncAllWithWebDav(): Result<String> = withContext(Dispatchers.IO) {
        if (!settingsStore.current.webDavEnabled) {
            return@withContext Result.failure(IllegalStateException("WebDAV sync is disabled in Settings"))
        }
        val localMap = loadAllLocal().toMutableMap()
        val remoteKeysRes = webDavClient.listRemoteBookmarkKeys()
        if (remoteKeysRes.isFailure) {
            val msg = remoteKeysRes.exceptionOrNull()?.message ?: "WebDAV unreachable"
            _lastSyncStatus.value = "Sync failed: $msg"
            return@withContext Result.failure(remoteKeysRes.exceptionOrNull()!!)
        }
        val remoteKeys = remoteKeysRes.getOrDefault(emptyList())
        val allKeys = (localMap.keys + remoteKeys).distinct()
        var pushed = 0
        var pulled = 0
        for (k in allKeys) {
            val loc = localMap[k]
            val rem = if (k in remoteKeys) webDavClient.fetchBookmark(k).getOrNull() else null
            val merged = mergeBookmarkStates(loc, rem) ?: continue
            val needPush = loc != null && (rem == null || loc.dirtyForSync || merged.updatedEpoch > rem.updatedEpoch + 0.5)
            val needPull = rem != null && (loc == null || rem.updatedEpoch > loc.updatedEpoch + 0.5 || merged.bookmarks.size > loc.bookmarks.size)
            if (needPush) {
                if (webDavClient.pushBookmark(merged).isSuccess) {
                    saveLocal(merged.copy(dirtyForSync = false))
                    pushed++
                }
            } else if (needPull) {
                saveLocal(merged.copy(dirtyForSync = false))
                pulled++
            }
        }
        val summary = "Synced ${allKeys.size} books (↑$pushed pushed, ↓$pulled pulled)"
        _lastSyncStatus.value = "$summary @ ${nowTimestampStr().substringAfter(' ')}"
        Result.success(summary)
    }

    /**
     * Lightweight reconnect flush: pushes only locally modified (`dirtyForSync`) bookmarks
     * when the device regains network connectivity.
     */
    suspend fun flushDirtyBookmarksIfNeeded(): Int = withContext(Dispatchers.IO) {
        if (!settingsStore.current.webDavEnabled || !settingsStore.current.autoSyncOnReconnect) return@withContext 0
        val dirtyEntries = loadAllLocal().values.filter { it.dirtyForSync }
        if (dirtyEntries.isEmpty()) return@withContext 0
        var pushed = 0
        for (loc in dirtyEntries) {
            val remote = webDavClient.fetchBookmark(loc.bookKey).getOrNull()
            val merged = mergeBookmarkStates(loc, remote) ?: loc
            if (webDavClient.pushBookmark(merged).isSuccess) {
                saveLocal(merged.copy(dirtyForSync = false))
                pushed++
            }
        }
        if (pushed > 0) {
            _lastSyncStatus.value = "Auto-synced $pushed offline book(s) @ ${nowTimestampStr().substringAfter(' ')}"
        }
        pushed
    }

    suspend fun setBookFinished(book: Audiobook, finished: Boolean): BookmarkState = withContext(Dispatchers.IO) {
        val existing = loadLocal(book.webdavKey) ?: book.bookmarkState
        val dur = existing?.totalDurationSec?.takeIf { it > 0.0 } ?: book.totalDurationSec
        val updated = (existing ?: BookmarkState(
            bookKey = book.webdavKey,
            catalogItemId = if (book.source != AudiobookSource.LOCAL_DOWNLOADS) book.id else "",
            title = book.title,
            authors = book.authors,
            filePath = book.dirPath,
            totalDurationSec = dur,
        )).copy(
            isFinished = finished,
            progressPct = if (finished) 100.0 else (if ((existing?.progressPct ?: 0.0) >= 98.5) 0.0 else (existing?.progressPct ?: 0.0)),
            totalElapsedSec = if (finished && dur > 0.0) dur else (existing?.totalElapsedSec ?: 0.0),
            updatedEpoch = System.currentTimeMillis() / 1000.0,
            dirtyForSync = true,
        )
        saveLocal(updated)
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            webDavClient.pushBookmark(updated).onSuccess {
                saveLocal(updated.copy(dirtyForSync = false))
                _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
            }
        }
        updated
    }

    suspend fun resetBookProgress(book: Audiobook): BookmarkState = withContext(Dispatchers.IO) {
        val existing = loadLocal(book.webdavKey) ?: book.bookmarkState
        val updated = (existing ?: BookmarkState(
            bookKey = book.webdavKey,
            catalogItemId = if (book.source != AudiobookSource.LOCAL_DOWNLOADS) book.id else "",
            title = book.title,
            authors = book.authors,
            filePath = book.dirPath,
            totalDurationSec = book.totalDurationSec,
        )).copy(
            chapterIndex = 0,
            chapterTitle = book.chapters.firstOrNull()?.title ?: "",
            positionSec = 0.0,
            totalElapsedSec = 0.0,
            progressPct = 0.0,
            isFinished = false,
            updatedEpoch = System.currentTimeMillis() / 1000.0,
            dirtyForSync = true,
        )
        saveLocal(updated)
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            webDavClient.pushBookmark(updated).onSuccess {
                saveLocal(updated.copy(dirtyForSync = false))
                _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
            }
        }
        updated
    }
}
