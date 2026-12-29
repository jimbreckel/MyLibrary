package com.mylibrary.audiobook.data

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.io.File
import java.util.concurrent.ConcurrentHashMap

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
    private val saveMutex = Mutex()
    private val syncScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val pendingRemotePushJobs = ConcurrentHashMap<String, Job>()
    private val pendingRemotePushLabels = ConcurrentHashMap<String, String>()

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

    /**
     * Delete a book's cached bookmark JSON strictly on this phone without modifying WebDAV or the MyLibrary server.
     */
    suspend fun deleteLocalOnly(bookKey: String) = withContext(Dispatchers.IO) {
        if (bookKey.isBlank()) return@withContext
        pendingRemotePushJobs.remove(bookKey)?.cancel()
        pendingRemotePushLabels.remove(bookKey)
        saveMutex.withLock {
            runCatching { fileForKey(bookKey).delete() }
        }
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

    private suspend fun fetchRemoteBookmarkBestEffort(bookKey: String): Result<BookmarkState?> {
        val srvRes = apiClient.fetchServerWebDavBookmark(bookKey)
        if (srvRes.isSuccess) return srvRes
        val s = settingsStore.current
        if (s.webDavEnabled && s.webDavPassword.isNotBlank()) {
            return webDavClient.fetchBookmark(bookKey)
        }
        return srvRes
    }

    private suspend fun pushRemoteBookmarkBestEffort(state: BookmarkState): Result<Unit> {
        val srvRes = apiClient.pushServerWebDavBookmark(state)
        if (srvRes.isSuccess) return srvRes
        val s = settingsStore.current
        if (s.webDavEnabled && s.webDavPassword.isNotBlank()) {
            return webDavClient.pushBookmark(state)
        }
        return srvRes
    }

    /**
     * Load the best merged bookmark state across Local, Server-provided state, and WebDAV.
     */
    suspend fun resolveMergedState(
        bookKey: String,
        serverState: BookmarkState? = null,
        skipRemote: Boolean = false,
    ): BookmarkState? = withContext(Dispatchers.IO) {
        val local = loadLocal(bookKey)
        var merged = mergeBookmarkStates(local, serverState)
        if (!skipRemote && !apiClient.isLikelyOffline() && settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            val remoteRes = withTimeoutOrNull(3000L) { fetchRemoteBookmarkBestEffort(bookKey) }
            remoteRes?.onSuccess { remote ->
                if (remote != null) {
                    merged = mergeBookmarkStates(merged, remote)
                    _lastSyncStatus.value = "Synced from WebDAV (${nowTimestampStr().substringAfter(' ')})"
                }
            }
        }
        merged?.let { saveLocal(it.copy(dirtyForSync = local?.dirtyForSync == true && it.updatedEpoch == local.updatedEpoch)) }
        merged
    }

    private fun scheduleRemotePush(bookKey: String, bookmarkLabel: String) {
        if (bookmarkLabel.isNotBlank()) {
            pendingRemotePushLabels[bookKey] = bookmarkLabel
        }
        val existingJob = pendingRemotePushJobs[bookKey]
        if (existingJob?.isActive == true) return
        val job = syncScope.launch {
            try {
                while (true) {
                    val latest = saveMutex.withLock { loadLocal(bookKey) } ?: break
                    val labelToSend = pendingRemotePushLabels.remove(bookKey).orEmpty()
                    if (!latest.dirtyForSync && labelToSend.isBlank()) break

                    var webDavOk = !(settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav)
                    if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
                        pushRemoteBookmarkBestEffort(latest).onSuccess {
                            webDavOk = true
                            _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
                        }.onFailure {
                            val pendingCnt = loadAllLocal().values.count { it.dirtyForSync }
                            _lastSyncStatus.value = "Saved in app ($pendingCnt queued until WebDAV is available)"
                        }
                    }
                    var serverOk = latest.catalogItemId.isBlank()
                    if (latest.catalogItemId.isNotBlank()) {
                        serverOk = apiClient.postPositionToServer(latest, labelToSend).isSuccess
                    }

                    var shouldRepeat = false
                    saveMutex.withLock {
                        val currentOnDisk = loadLocal(bookKey)
                        if (currentOnDisk != null) {
                            if (webDavOk && serverOk && currentOnDisk.updatedEpoch == latest.updatedEpoch) {
                                saveLocal(currentOnDisk.copy(dirtyForSync = false))
                            } else if (webDavOk && serverOk && currentOnDisk.updatedEpoch > latest.updatedEpoch) {
                                shouldRepeat = true
                            }
                        }
                    }
                    if (!shouldRepeat || !(webDavOk && serverOk)) break
                }
            } finally {
                pendingRemotePushJobs.remove(bookKey)
            }
        }
        pendingRemotePushJobs[bookKey] = job
    }

    /**
     * Persist listening position and/or add a bookmark pin immediately to local disk
     * without holding `saveMutex` across any network I/O, then push in the background.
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
        minUpdatedEpoch: Double = 0.0,
    ): BookmarkState = withContext(Dispatchers.IO) {
        val capturedEpoch = maxOf(System.currentTimeMillis() / 1000.0, minUpdatedEpoch)
        val savedLocal = saveMutex.withLock {
            val existing = loadLocal(book.webdavKey) ?: book.bookmarkState
            // Anti-stale guard: never overwrite newer local playback progress with an older position snapshot
            if (bookmarkLabel.isBlank() && existing != null && capturedEpoch + 0.05 < existing.updatedEpoch) {
                return@withLock existing
            }
            val pins = (existing?.bookmarks ?: emptyList()).toMutableList()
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
                linkedEbook = existing?.linkedEbook,
                isFinished = if (pct >= 98.5) true else (existing?.isFinished == true && pct >= 95.0),
                updatedEpoch = capturedEpoch,
                dirtyForSync = true,
            )
            saveLocal(state)
            state
        }

        val hasExtWebDavCreds = settingsStore.current.webDavEnabled &&
            settingsStore.current.webDavExternalUrl.isNotBlank() &&
            settingsStore.current.webDavPassword.isNotBlank()
        if (!apiClient.isLikelyOffline() || hasExtWebDavCreds) {
            scheduleRemotePush(savedLocal.bookKey, bookmarkLabel)
        } else {
            val pendingCnt = loadAllLocal().values.count { it.dirtyForSync }
            _lastSyncStatus.value = "Saved in app ($pendingCnt queued until WebDAV is available)"
        }
        savedLocal
    }

    /**
     * Add a bookmark pin (such as "Before Jump") WITHOUT overwriting the book's active play position.
     */
    suspend fun addBookmarkPinOnly(
        book: Audiobook,
        pinChapterIndex: Int,
        pinChapterTitle: String,
        pinPositionSec: Double,
        pinTotalElapsedSec: Double,
        totalDurationSec: Double,
        label: String,
    ): BookmarkState? = withContext(Dispatchers.IO) {
        saveMutex.withLock {
            val existing = loadLocal(book.webdavKey) ?: book.bookmarkState ?: return@withContext null
            val cleanPos = pinPositionSec.coerceAtLeast(0.0)
            val cleanDur = if (totalDurationSec > 0.0) totalDurationSec else existing.totalDurationSec
            val pinPct = if (cleanDur > 0.0) ((pinTotalElapsedSec / cleanDur) * 100.0).coerceIn(0.0, 100.0) else 0.0
            val pins = existing.bookmarks.toMutableList()
            pins.add(
                0,
                BookmarkPin(
                    id = "bm_${System.currentTimeMillis()}",
                    label = label.ifBlank { "Bookmark" }.take(200),
                    chapterIndex = pinChapterIndex,
                    chapterTitle = pinChapterTitle.take(250),
                    positionSec = cleanPos,
                    formattedPosition = formatHms(cleanPos),
                    createdAt = nowTimestampStr(),
                    totalElapsedSec = pinTotalElapsedSec.coerceAtLeast(0.0),
                    progressPct = pinPct,
                )
            )
            val cappedPins = pins
                .sortedWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })
                .take(MAX_BOOKMARKS_PER_BOOK)
            val updated = existing.copy(
                bookmarks = cappedPins,
                updatedEpoch = maxOf(existing.updatedEpoch, System.currentTimeMillis() / 1000.0),
                dirtyForSync = true,
            )
            saveLocal(updated)
            updated
        }
    }

    /**
     * Save or update `linkedEbook` inside the local audiobook `<bookKey>.json` bookmark file
     * (and push to WebDAV) without changing play position.
     */
    suspend fun saveLinkedEbook(book: Audiobook, linked: LinkedEbookInfo?): BookmarkState =
        withContext(Dispatchers.IO) {
            saveMutex.withLock {
                val existing = loadLocal(book.webdavKey) ?: book.bookmarkState ?: BookmarkState(
                    bookKey = book.webdavKey,
                    catalogItemId = if (book.source != AudiobookSource.LOCAL_DOWNLOADS) book.id else "",
                    title = book.title,
                    authors = book.authors,
                    filePath = book.dirPath,
                    totalDurationSec = book.totalDurationSec,
                    updatedEpoch = System.currentTimeMillis() / 1000.0,
                )
                val updated = existing.copy(linkedEbook = linked)
                saveLocal(updated)
                if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
                    pushRemoteBookmarkBestEffort(updated)
                }
                updated
            }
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
            var davOk = !(settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav)
            if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
                pushRemoteBookmarkBestEffort(updated).onSuccess {
                    davOk = true
                    _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
                }.onFailure {
                    val pendingCnt = loadAllLocal().values.count { it.dirtyForSync }
                    _lastSyncStatus.value = "Saved in app ($pendingCnt queued until WebDAV is available)"
                }
            }
            var srvOk = updated.catalogItemId.isBlank()
            if (updated.catalogItemId.isNotBlank()) {
                srvOk = apiClient.deleteBookmarkOnServer(updated.catalogItemId, bookmarkId).isSuccess
            }
            if (davOk && srvOk) {
                saveLocal(updated.copy(dirtyForSync = false))
            }
            updated
        }

    /**
     * Full two-way WebDAV sync: uses the fast 1-request MyLibrary Server WebDAV bridge first
     * (`/webdav/Apps/Audiobooks/<bookKey>.json`, no port 5005 or password required), falling back to
     * direct Synology WebDAV when away from LAN if a WebDAV password is set.
     */
    suspend fun syncAllWithWebDav(): Result<String> = withContext(Dispatchers.IO) {
        val localMap = loadAllLocal().toMutableMap()

        // 1. Fast path: 1-request MyLibrary Server WebDAV bridge
        val serverAllRes = apiClient.fetchAllServerWebDavBookmarks()
        if (serverAllRes.isSuccess) {
            val remoteMap = serverAllRes.getOrDefault(emptyMap())
            val allKeys = (localMap.keys + remoteMap.keys).distinct()
            var pushed = 0
            var pulled = 0
            for (k in allKeys) {
                val loc = localMap[k]
                val rem = remoteMap[k]
                val merged = mergeBookmarkStates(loc, rem) ?: continue
                val needPush = loc != null && (rem == null || loc.dirtyForSync || merged.updatedEpoch > rem.updatedEpoch + 0.5)
                val needPull = rem != null && (loc == null || rem.updatedEpoch > loc.updatedEpoch + 0.5 || merged.bookmarks.size > loc.bookmarks.size)
                if (needPush) {
                    val davPushed = apiClient.pushServerWebDavBookmark(merged).isSuccess
                    val srvPushed = if (merged.catalogItemId.isNotBlank()) {
                        apiClient.postPositionToServer(merged, "").isSuccess
                    } else true
                    if (davPushed) {
                        saveLocal(merged.copy(dirtyForSync = !srvPushed))
                        pushed++
                    }
                } else if (needPull) {
                    saveLocal(merged.copy(dirtyForSync = false))
                    if (merged.catalogItemId.isNotBlank()) {
                        apiClient.postPositionToServer(merged, "")
                    }
                    pulled++
                }
            }
            val summary = "Synced ${allKeys.size} books (↑$pushed pushed, ↓$pulled pulled)"
            _lastSyncStatus.value = "$summary @ ${nowTimestampStr().substringAfter(' ')}"
            return@withContext Result.success(summary)
        }

        // 2. Fallback: Direct Synology WebDAV (requires WebDAV enabled + password if auth-protected)
        if (!settingsStore.current.webDavEnabled) {
            val srvMsg = serverAllRes.exceptionOrNull()?.message ?: "Server unreachable"
            return@withContext Result.failure(IllegalStateException("MyLibrary server unreachable ($srvMsg) and WebDAV sync is disabled"))
        }
        val remoteKeysRes = webDavClient.listRemoteBookmarkKeys()
        if (remoteKeysRes.isFailure) {
            val err = remoteKeysRes.exceptionOrNull()!!
            val msg = err.message ?: "WebDAV unreachable"
            _lastSyncStatus.value = "Sync failed: $msg"
            return@withContext Result.failure(err)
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
                val davPushed = webDavClient.pushBookmark(merged).isSuccess
                val srvPushed = if (merged.catalogItemId.isNotBlank()) {
                    apiClient.postPositionToServer(merged, "").isSuccess
                } else true
                if (davPushed) {
                    saveLocal(merged.copy(dirtyForSync = !srvPushed))
                    pushed++
                }
            } else if (needPull) {
                saveLocal(merged.copy(dirtyForSync = false))
                if (merged.catalogItemId.isNotBlank()) {
                    apiClient.postPositionToServer(merged, "")
                }
                pulled++
            }
        }
        val summary = "Synced ${allKeys.size} books via WebDAV (↑$pushed pushed, ↓$pulled pulled)"
        _lastSyncStatus.value = "$summary @ ${nowTimestampStr().substringAfter(' ')}"
        Result.success(summary)
    }

    /**
     * Lightweight reconnect flush: pushes only locally modified (`dirtyForSync`) bookmarks
     * when the device regains network connectivity.
     */
    suspend fun flushDirtyBookmarksIfNeeded(): Int = withContext(Dispatchers.IO) {
        if (!settingsStore.current.autoSyncOnReconnect) return@withContext 0
        val dirtyEntries = loadAllLocal().values.filter { it.dirtyForSync }
        if (dirtyEntries.isEmpty()) return@withContext 0
        var pushed = 0
        for (loc in dirtyEntries) {
            var davOk = !settingsStore.current.webDavEnabled
            var merged = loc
            if (settingsStore.current.webDavEnabled) {
                val remote = fetchRemoteBookmarkBestEffort(loc.bookKey).getOrNull()
                merged = mergeBookmarkStates(loc, remote) ?: loc
                davOk = pushRemoteBookmarkBestEffort(merged).isSuccess
            }
            val srvOk = if (merged.catalogItemId.isNotBlank()) {
                apiClient.postPositionToServer(merged, "").isSuccess
            } else true
            if (davOk && srvOk) {
                saveLocal(merged.copy(dirtyForSync = false))
                pushed++
            } else if (davOk) {
                saveLocal(merged.copy(dirtyForSync = true))
            }
        }
        val remaining = loadAllLocal().values.count { it.dirtyForSync }
        if (pushed > 0) {
            _lastSyncStatus.value = if (remaining > 0) {
                "Auto-synced $pushed book(s) ($remaining still queued)"
            } else {
                "Auto-synced $pushed offline book(s) @ ${nowTimestampStr().substringAfter(' ')}"
            }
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
        var davOk = !(settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav)
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            pushRemoteBookmarkBestEffort(updated).onSuccess {
                davOk = true
                _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
            }.onFailure {
                val pendingCnt = loadAllLocal().values.count { it.dirtyForSync }
                _lastSyncStatus.value = "Saved in app ($pendingCnt queued until WebDAV is available)"
            }
        }
        val srvOk = if (updated.catalogItemId.isNotBlank()) {
            apiClient.postPositionToServer(updated, "").isSuccess
        } else true
        if (davOk && srvOk) saveLocal(updated.copy(dirtyForSync = false))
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
        var davOk = !(settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav)
        if (settingsStore.current.webDavEnabled && settingsStore.current.autoSyncWebDav) {
            pushRemoteBookmarkBestEffort(updated).onSuccess {
                davOk = true
                _lastSyncStatus.value = "WebDAV synced @ ${nowTimestampStr().substringAfter(' ')}"
            }.onFailure {
                val pendingCnt = loadAllLocal().values.count { it.dirtyForSync }
                _lastSyncStatus.value = "Saved in app ($pendingCnt queued until WebDAV is available)"
            }
        }
        val srvOk = if (updated.catalogItemId.isNotBlank()) {
            apiClient.postPositionToServer(updated, "").isSuccess
        } else true
        if (davOk && srvOk) saveLocal(updated.copy(dirtyForSync = false))
        updated
    }
}
