package com.mylibrary.video.data

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.util.UUID

/**
 * Offline-first bookmark & course progress repository.
 * Saves atomically to `filesDir/video_bookmarks/<safe_key>.json` first with `dirtyForSync = true`,
 * then pushes/merges with MyLibrary server (`/api/video/`) and Synology WebDAV (`Apps/Videos/<key>.json`).
 */
class VideoBookmarkRepository(
    context: Context,
    private val apiClient: VideoApiClient,
) {
    private val storeDir = File(context.filesDir, "video_bookmarks").apply { mkdirs() }

    private fun localFileFor(itemId: String, webdavKey: String): File {
        val key = (webdavKey.ifBlank { itemId }).replace(Regex("[^a-zA-Z0-9._-]+"), "_").trim('_').ifBlank { "course" }
        return File(storeDir, "$key.json")
    }

    fun readLocal(itemId: String, webdavKey: String): VideoBookmarkState? {
        val f = localFileFor(itemId, webdavKey)
        if (!f.exists()) return null
        return runCatching {
            apiClient.parseBookmarkStateJson(JSONObject(f.readText()), itemId, webdavKey)
        }.getOrNull()
    }

    fun writeLocal(state: VideoBookmarkState) {
        val f = localFileFor(state.itemId, state.webdavKey)
        val tmp = File(storeDir, ".${f.name}.tmp")
        val json = apiClient.serializeBookmarkStateJson(state)
        tmp.writeText(json.toString(2))
        if (f.exists()) f.delete()
        if (!tmp.renameTo(f)) {
            tmp.copyTo(f, overwrite = true)
            tmp.delete()
        }
    }

    fun deleteLocalOnly(itemId: String, webdavKey: String) {
        runCatching {
            val f = localFileFor(itemId, webdavKey)
            if (f.exists()) f.delete()
        }
    }

    private fun computeProgressPct(
        lessonIndex: Int,
        positionSec: Double,
        lessonDurationSec: Double,
        completedLessons: List<Int>,
        lessonsCount: Int,
    ): Double {
        val total = lessonsCount.coerceAtLeast(1)
        val compSet = completedLessons.filter { it in 0 until total }.toSet()
        if (total == 1) {
            if (0 in compSet) return 100.0
            return if (lessonDurationSec > 0.0) ((positionSec / lessonDurationSec) * 100.0).coerceIn(0.0, 100.0) else 0.0
        }
        val frac = if (lessonIndex !in compSet && lessonDurationSec > 0.0) {
            (positionSec / lessonDurationSec).coerceIn(0.0, 0.95)
        } else 0.0
        return (((compSet.size + frac) / total.toDouble()) * 100.0).coerceIn(0.0, 100.0)
    }

    fun mergeStates(local: VideoBookmarkState?, remote: VideoBookmarkState?): VideoBookmarkState? {
        if (local == null) return remote
        if (remote == null) return local

        val deletedSet = (local.deletedPinIds + remote.deletedPinIds).distinct()
        val pinsById = linkedMapOf<String, VideoBookmarkPin>()
        (remote.bookmarks + local.bookmarks).forEach { pin ->
            if (pin.id !in deletedSet) {
                val existing = pinsById[pin.id]
                if (existing == null || pin.createdEpoch >= existing.createdEpoch) {
                    pinsById[pin.id] = pin
                }
            }
        }
        val mergedPins = pinsById.values.sortedWith(compareBy<VideoBookmarkPin> { it.lessonIndex }.thenBy { it.positionSec })

        val winner = if (local.updatedEpoch >= remote.updatedEpoch) local else remote
        val mergedCompleted = (local.completedLessons + remote.completedLessons).distinct().sorted()
        val totalL = maxOf(local.lessonsCount, remote.lessonsCount, 1)
        val pct = computeProgressPct(
            lessonIndex = winner.lessonIndex,
            positionSec = winner.positionSec,
            lessonDurationSec = winner.lessonDurationSec,
            completedLessons = mergedCompleted,
            lessonsCount = totalL,
        )

        return winner.copy(
            completedLessons = mergedCompleted,
            progressPct = pct,
            bookmarks = mergedPins,
            deletedPinIds = deletedSet,
            dirtyForSync = local.dirtyForSync && local.updatedEpoch > remote.updatedEpoch,
        )
    }

    suspend fun savePosition(
        itemId: String,
        webdavKey: String,
        title: String,
        filePath: String,
        lessonIndex: Int,
        lessonTitle: String,
        sectionTitle: String,
        positionSec: Double,
        lessonDurationSec: Double,
        lessonsCount: Int,
        playbackRate: Float,
        markCompleted: Boolean = false,
    ): VideoBookmarkState = withContext(Dispatchers.IO) {
        val nowEp = System.currentTimeMillis().toDouble() / 1000.0
        val prev = readLocal(itemId, webdavKey) ?: VideoBookmarkState(itemId = itemId, webdavKey = webdavKey)
        val compSet = prev.completedLessons.toMutableSet()
        if (markCompleted || (lessonDurationSec >= 15.0 && positionSec >= lessonDurationSec * 0.90)) {
            compSet.add(lessonIndex)
        }
        val compList = compSet.sorted()
        val pct = computeProgressPct(lessonIndex, positionSec, lessonDurationSec, compList, lessonsCount)
        val next = prev.copy(
            itemId = itemId,
            webdavKey = webdavKey,
            title = title.ifBlank { prev.title },
            filePath = filePath.ifBlank { prev.filePath },
            lessonIndex = lessonIndex,
            lessonTitle = lessonTitle,
            sectionTitle = sectionTitle,
            positionSec = positionSec,
            lessonDurationSec = lessonDurationSec,
            lessonsCount = lessonsCount.coerceAtLeast(1),
            completedLessons = compList,
            progressPct = pct,
            playbackRate = playbackRate,
            updatedEpoch = nowEp,
            dirtyForSync = true,
        )
        writeLocal(next)
        if (apiClient.pushRemoteBookmarkJson(webdavKey, apiClient.serializeBookmarkStateJson(next.copy(dirtyForSync = false)))) {
            val clean = next.copy(dirtyForSync = false)
            writeLocal(clean)
            return@withContext clean
        }
        next
    }

    suspend fun toggleLessonCompleted(
        detail: VideoCourseDetail,
        lessonIndex: Int,
    ): VideoBookmarkState = withContext(Dispatchers.IO) {
        val nowEp = System.currentTimeMillis().toDouble() / 1000.0
        val prev = readLocal(detail.itemId, detail.webdavKey) ?: detail.bookmarkState
        val compSet = prev.completedLessons.toMutableSet()
        val targetCompleted = if (lessonIndex in compSet) {
            compSet.remove(lessonIndex)
            false
        } else {
            compSet.add(lessonIndex)
            true
        }
        val compList = compSet.sorted()
        val pct = computeProgressPct(prev.lessonIndex, prev.positionSec, prev.lessonDurationSec, compList, detail.lessonsCount)
        val next = prev.copy(
            completedLessons = compList,
            progressPct = pct,
            updatedEpoch = nowEp,
            dirtyForSync = true,
        )
        writeLocal(next)
        runCatching {
            apiClient.postVideoAction(
                JSONObject().apply {
                    put("action", "toggle_lesson_completed")
                    put("item_id", detail.itemId)
                    put("lesson_index", lessonIndex)
                    put("completed", targetCompleted)
                    put("lessons_count", detail.lessonsCount)
                    put("title", detail.title)
                    put("file_path", detail.filePath)
                }
            )
        }
        if (apiClient.pushRemoteBookmarkJson(detail.webdavKey, apiClient.serializeBookmarkStateJson(next.copy(dirtyForSync = false)))) {
            val clean = next.copy(dirtyForSync = false)
            writeLocal(clean)
            return@withContext clean
        }
        next
    }

    suspend fun addOrUpdateBookmarkPin(
        detail: VideoCourseDetail,
        lessonIndex: Int,
        lessonTitle: String,
        sectionTitle: String,
        positionSec: Double,
        label: String,
        note: String,
        editingPinId: String? = null,
    ): VideoBookmarkState = withContext(Dispatchers.IO) {
        val nowEp = System.currentTimeMillis().toDouble() / 1000.0
        val prev = readLocal(detail.itemId, detail.webdavKey) ?: detail.bookmarkState
        val cleanLabel = label.trim().ifBlank { note.trim().take(48).ifBlank { "Bookmarked Moment" } }
        val cleanNote = note.trim()

        val updatedPins = if (!editingPinId.isNullOrBlank()) {
            prev.bookmarks.map { p ->
                if (p.id == editingPinId) p.copy(label = cleanLabel, note = cleanNote, createdEpoch = nowEp) else p
            }
        } else {
            val newPin = VideoBookmarkPin(
                id = "vbm_${UUID.randomUUID().toString().replace("-", "").take(10)}",
                lessonIndex = lessonIndex,
                lessonNumber = lessonIndex + 1,
                lessonTitle = lessonTitle,
                sectionTitle = sectionTitle,
                positionSec = positionSec,
                formattedPosition = formatHms(positionSec),
                label = cleanLabel,
                note = cleanNote,
                createdEpoch = nowEp,
            )
            (prev.bookmarks + newPin).sortedWith(compareBy<VideoBookmarkPin> { it.lessonIndex }.thenBy { it.positionSec })
        }

        val next = prev.copy(
            bookmarks = updatedPins,
            updatedEpoch = nowEp,
            dirtyForSync = true,
        )
        writeLocal(next)

        if (!editingPinId.isNullOrBlank()) {
            runCatching {
                apiClient.postVideoAction(
                    JSONObject().apply {
                        put("action", "update_bookmark")
                        put("item_id", detail.itemId)
                        put("bookmark_id", editingPinId)
                        put("label", cleanLabel)
                        put("note", cleanNote)
                    }
                )
            }
        }
        if (apiClient.pushRemoteBookmarkJson(detail.webdavKey, apiClient.serializeBookmarkStateJson(next.copy(dirtyForSync = false)))) {
            val clean = next.copy(dirtyForSync = false)
            writeLocal(clean)
            return@withContext clean
        }
        next
    }

    suspend fun deleteBookmarkPin(
        detail: VideoCourseDetail,
        pinId: String,
    ): VideoBookmarkState = withContext(Dispatchers.IO) {
        val nowEp = System.currentTimeMillis().toDouble() / 1000.0
        val prev = readLocal(detail.itemId, detail.webdavKey) ?: detail.bookmarkState
        val next = prev.copy(
            bookmarks = prev.bookmarks.filterNot { it.id == pinId },
            deletedPinIds = (prev.deletedPinIds + pinId).distinct(),
            updatedEpoch = nowEp,
            dirtyForSync = true,
        )
        writeLocal(next)
        runCatching {
            apiClient.postVideoAction(
                JSONObject().apply {
                    put("action", "delete_bookmark")
                    put("item_id", detail.itemId)
                    put("bookmark_id", pinId)
                }
            )
        }
        if (apiClient.pushRemoteBookmarkJson(detail.webdavKey, apiClient.serializeBookmarkStateJson(next.copy(dirtyForSync = false)))) {
            val clean = next.copy(dirtyForSync = false)
            writeLocal(clean)
            return@withContext clean
        }
        next
    }

    suspend fun syncWithRemote(itemId: String, webdavKey: String, serverState: VideoBookmarkState?): VideoBookmarkState =
        withContext(Dispatchers.IO) {
            val local = readLocal(itemId, webdavKey)
            val davJson = apiClient.fetchRemoteBookmarkJson(webdavKey)
            val davState = davJson?.let { apiClient.parseBookmarkStateJson(it, itemId, webdavKey) }
            val remoteBest = mergeStates(serverState, davState)
            val merged = mergeStates(local, remoteBest)
                ?: VideoBookmarkState(itemId = itemId, webdavKey = webdavKey)
            writeLocal(merged)
            if (merged.dirtyForSync || (local != null && remoteBest != null && local.updatedEpoch > remoteBest.updatedEpoch + 0.5)) {
                if (apiClient.pushRemoteBookmarkJson(webdavKey, apiClient.serializeBookmarkStateJson(merged.copy(dirtyForSync = false)))) {
                    val clean = merged.copy(dirtyForSync = false)
                    writeLocal(clean)
                    return@withContext clean
                }
            }
            merged
        }

    suspend fun flushAllDirty(): Int = withContext(Dispatchers.IO) {
        var pushed = 0
        storeDir.listFiles()?.forEach { f ->
            if (!f.isFile || !f.name.endsWith(".json")) return@forEach
            val st = runCatching { apiClient.parseBookmarkStateJson(JSONObject(f.readText())) }.getOrNull() ?: return@forEach
            if (st.dirtyForSync && st.webdavKey.isNotBlank()) {
                if (apiClient.pushRemoteBookmarkJson(st.webdavKey, apiClient.serializeBookmarkStateJson(st.copy(dirtyForSync = false)))) {
                    writeLocal(st.copy(dirtyForSync = false))
                    pushed += 1
                }
            }
        }
        pushed
    }
}
