package com.mylibrary.audiobook.data

import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

enum class AudiobookSource {
    MYLIBRARY_STREAM,
    MYLIBRARY_DOWNLOADED,
    LOCAL_DOWNLOADS
}

data class AudiobookChapter(
    val index: Int,
    val title: String,
    val fileName: String,
    val uri: String,
    val durationSec: Double = 0.0,
    val sizeBytes: Long = 0L,
    val startMs: Long = 0L,
    val endMs: Long = -1L,
)

data class CompanionPdf(
    val fileName: String,
    val urlOrUri: String,
)

data class BookmarkPin(
    val id: String,
    val label: String,
    val chapterIndex: Int,
    val chapterTitle: String,
    val positionSec: Double,
    val formattedPosition: String,
    val createdAt: String,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("id", id)
        put("label", label)
        put("chapter_index", chapterIndex)
        put("chapter_title", chapterTitle)
        put("position_sec", positionSec)
        put("formatted_position", formattedPosition)
        put("created_at", createdAt)
    }

    companion object {
        fun fromJson(obj: JSONObject): BookmarkPin = BookmarkPin(
            id = obj.optString("id", "bm_${System.currentTimeMillis()}"),
            label = obj.optString("label", "Bookmark"),
            chapterIndex = obj.optInt("chapter_index", 0),
            chapterTitle = obj.optString("chapter_title", ""),
            positionSec = obj.optDouble("position_sec", 0.0),
            formattedPosition = obj.optString("formatted_position", formatHms(obj.optDouble("position_sec", 0.0))),
            createdAt = obj.optString("created_at", ""),
        )
    }
}

data class BookmarkState(
    val bookKey: String,
    val catalogItemId: String = "",
    val title: String = "",
    val authors: String = "",
    val filePath: String = "",
    val chapterIndex: Int = 0,
    val chapterTitle: String = "",
    val positionSec: Double = 0.0,
    val totalElapsedSec: Double = 0.0,
    val totalDurationSec: Double = 0.0,
    val progressPct: Double = 0.0,
    val playbackRate: Float = 1.0f,
    val sleepTimerMinutes: Int = 30,
    val bookmarks: List<BookmarkPin> = emptyList(),
    val deletedBookmarkIds: List<String> = emptyList(),
    val updatedEpoch: Double = 0.0,
    val dirtyForSync: Boolean = false,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("version", 1)
        put("book_key", bookKey)
        put("catalog_item_id", catalogItemId)
        put("title", title)
        put("authors", authors)
        put("file_path", filePath)
        put("chapter_index", chapterIndex)
        put("chapter_title", chapterTitle)
        put("position_sec", (positionSec * 100.0).toLong() / 100.0)
        put("total_elapsed_sec", (totalElapsedSec * 100.0).toLong() / 100.0)
        put("total_duration_sec", (totalDurationSec * 100.0).toLong() / 100.0)
        put("progress_pct", (progressPct * 100.0).toLong() / 100.0)
        put("playback_rate", playbackRate.toDouble())
        put("sleep_timer_minutes", sleepTimerMinutes)
        put("bookmarks", JSONArray().apply { bookmarks.forEach { put(it.toJson()) } })
        put("deleted_bookmark_ids", JSONArray().apply { deletedBookmarkIds.takeLast(100).forEach { put(it) } })
        put("updated_epoch", updatedEpoch)
    }

    companion object {
        fun fromJson(obj: JSONObject, fallbackKey: String = ""): BookmarkState {
            val pinsArr = obj.optJSONArray("bookmarks") ?: JSONArray()
            val pins = buildList {
                for (i in 0 until pinsArr.length()) {
                    pinsArr.optJSONObject(i)?.let { add(BookmarkPin.fromJson(it)) }
                }
            }
            val delArr = obj.optJSONArray("deleted_bookmark_ids") ?: JSONArray()
            val dels = buildList {
                for (i in 0 until delArr.length()) {
                    val v = delArr.optString(i, "")
                    if (v.isNotBlank()) add(v)
                }
            }
            return BookmarkState(
                bookKey = obj.optString("book_key", "").ifBlank { fallbackKey },
                catalogItemId = obj.optString("catalog_item_id", ""),
                title = obj.optString("title", ""),
                authors = obj.optString("authors", ""),
                filePath = obj.optString("file_path", ""),
                chapterIndex = obj.optInt("chapter_index", 0),
                chapterTitle = obj.optString("chapter_title", ""),
                positionSec = obj.optDouble("position_sec", 0.0),
                totalElapsedSec = obj.optDouble("total_elapsed_sec", 0.0),
                totalDurationSec = obj.optDouble("total_duration_sec", 0.0),
                progressPct = obj.optDouble("progress_pct", 0.0),
                playbackRate = obj.optDouble("playback_rate", 1.0).toFloat().coerceIn(0.5f, 3.0f),
                sleepTimerMinutes = obj.optInt("sleep_timer_minutes", 30).coerceIn(1, 480),
                bookmarks = pins,
                deletedBookmarkIds = dels,
                updatedEpoch = obj.optDouble("updated_epoch", 0.0),
            )
        }
    }
}

data class Audiobook(
    val id: String,
    val webdavKey: String,
    val title: String,
    val authors: String = "",
    val publisher: String = "",
    val asin: String = "",
    val coverUrl: String? = null,
    val dirPath: String = "",
    val source: AudiobookSource = AudiobookSource.MYLIBRARY_STREAM,
    val totalDurationSec: Double = 0.0,
    val totalSizeBytes: Long = 0L,
    val chapters: List<AudiobookChapter> = emptyList(),
    val companionPdfs: List<CompanionPdf> = emptyList(),
    val bookmarkState: BookmarkState? = null,
    val isDownloaded: Boolean = false,
)

enum class SleepTimerMode {
    OFF,
    MINUTES,
    END_OF_CHAPTER
}

data class SleepTimerState(
    val mode: SleepTimerMode = SleepTimerMode.OFF,
    val remainingSec: Int = 0,
    val startedMinutes: Int = 30,
    val endsAtMs: Long = 0L,
    val statusNote: String = "",
)

data class DownloadProgress(
    val bookId: String,
    val title: String,
    val currentChapter: Int,
    val totalChapters: Int,
    val bytesDownloaded: Long,
    val totalBytes: Long,
    val isFailed: Boolean = false,
    val errorMessage: String? = null,
) {
    val fraction: Float
        get() = when {
            totalBytes > 0 -> (bytesDownloaded.toFloat() / totalBytes.toFloat()).coerceIn(0f, 1f)
            totalChapters > 0 -> (currentChapter.toFloat() / totalChapters.toFloat()).coerceIn(0f, 1f)
            else -> 0f
        }
}

/**
 * Deterministic slug matching MyLibrary backend (`catalog/opds.py:compute_audiobook_webdav_key`)
 * so MyLibrary Web Player, Android Streaming, and local Android Downloads all map to the
 * exact same `Apps/Audiobooks/<slug>.json` file on WebDAV.
 */
fun computeWebDavBookKey(title: String = "", filePath: String = "", itemId: String = ""): String {
    var raw = ""
    if (filePath.isNotBlank()) {
        val norm = filePath.replace('\\', '/').trimEnd('/')
        var base = norm.substringAfterLast('/')
        base = base.replace(Regex("\\.(m4b|m4a|mp3|opus|ogg|flac|aac|wav)$", RegexOption.IGNORE_CASE), "")
        base = base.replace(Regex("[-_\\s]+B0[A-Z0-9]{8}$", RegexOption.IGNORE_CASE), "")
        if (base.isNotBlank() && base.lowercase() !in setOf("audiobooks", "downloads")) {
            raw = base
        }
    }
    if (raw.isBlank() && title.isNotBlank()) {
        raw = title
    }
    val slug = raw.lowercase()
        .replace(Regex("[^a-z0-9]+"), "_")
        .trim('_')
        .let { if (it.length > 96) it.substring(0, 96).trimEnd('_') else it }
    if (slug.isNotBlank()) return slug
    return itemId.replace(Regex("[^a-zA-Z0-9_-]+"), "").ifBlank { "audiobook" }
}

fun formatHms(seconds: Double): String {
    val total = seconds.toLong().coerceAtLeast(0L)
    val h = total / 3600
    val m = (total % 3600) / 60
    val s = total % 60
    return if (h > 0) String.format(Locale.US, "%d:%02d:%02d", h, m, s)
    else String.format(Locale.US, "%d:%02d", m, s)
}

fun nowTimestampStr(): String =
    SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())

fun mergeBookmarkStates(local: BookmarkState?, remote: BookmarkState?): BookmarkState? {
    if (local == null) return remote
    if (remote == null) return local

    val primary = if (remote.updatedEpoch > local.updatedEpoch + 1.0) remote else local
    val secondary = if (primary === remote) local else remote

    val deletedSet = (local.deletedBookmarkIds + remote.deletedBookmarkIds).toSet()
    val seenIds = HashSet<String>()
    val mergedPins = mutableListOf<BookmarkPin>()
    for (pin in primary.bookmarks + secondary.bookmarks) {
        if (pin.id.isNotBlank()) {
            if (pin.id in deletedSet || !seenIds.add(pin.id)) continue
        }
        mergedPins.add(pin)
    }
    mergedPins.sortByDescending { it.createdAt }

    return primary.copy(
        bookKey = primary.bookKey.ifBlank { secondary.bookKey },
        catalogItemId = primary.catalogItemId.ifBlank { secondary.catalogItemId },
        title = primary.title.ifBlank { secondary.title },
        authors = primary.authors.ifBlank { secondary.authors },
        filePath = primary.filePath.ifBlank { secondary.filePath },
        totalDurationSec = if (primary.totalDurationSec > 0) primary.totalDurationSec else secondary.totalDurationSec,
        bookmarks = mergedPins.take(50),
        deletedBookmarkIds = deletedSet.toList().takeLast(100),
        updatedEpoch = maxOf(local.updatedEpoch, remote.updatedEpoch),
        dirtyForSync = false,
    )
}
