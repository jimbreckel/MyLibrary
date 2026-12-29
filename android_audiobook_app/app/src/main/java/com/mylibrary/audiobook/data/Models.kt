package com.mylibrary.audiobook.data

import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

const val MAX_BOOKMARKS_PER_BOOK = 10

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

data class SceneIllustration(
    val id: String,
    val order: Int,
    val caption: String,
    val chapterIndex: Int,
    val positionSec: Double,
    val totalElapsedSec: Double,
    val bookPct: Double,
    val imageUrl: String,
)

data class BookmarkPin(
    val id: String,
    val label: String,
    val chapterIndex: Int,
    val chapterTitle: String,
    val positionSec: Double,
    val formattedPosition: String,
    val createdAt: String,
    val totalElapsedSec: Double = 0.0,
    val progressPct: Double = 0.0,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("id", id)
        put("label", label)
        put("chapter_index", chapterIndex)
        put("chapter_title", chapterTitle)
        put("position_sec", positionSec)
        put("formatted_position", formattedPosition)
        put("created_at", createdAt)
        if (totalElapsedSec > 0.0) {
            put("total_elapsed_sec", (totalElapsedSec * 100.0).toLong() / 100.0)
        }
        if (progressPct > 0.0) {
            put("progress_pct", (progressPct * 100.0).toLong() / 100.0)
        }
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
            totalElapsedSec = obj.optDouble("total_elapsed_sec", 0.0).takeIf { !it.isNaN() && it > 0.0 } ?: 0.0,
            progressPct = obj.optDouble("progress_pct", 0.0).takeIf { !it.isNaN() && it > 0.0 } ?: 0.0,
        )
    }
}

data class LinkedEbookInfo(
    val unlinked: Boolean = false,
    val mode: String = "auto",
    val bookItemId: String = "",
    val bookTitle: String = "",
    val bookAuthors: String = "",
    val epubFileId: String = "",
    val epubFileName: String = "",
    val epubFilePath: String = "",
    val moonPoFile: String = "",
    val linkedAt: String = "",
    val linkedEpoch: Double = 0.0,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("unlinked", unlinked)
        put("mode", mode)
        put("book_item_id", bookItemId)
        put("book_title", bookTitle)
        put("book_authors", bookAuthors)
        put("epub_file_id", epubFileId)
        put("epub_file_name", epubFileName)
        put("epub_file_path", epubFilePath)
        put("moon_po_file", moonPoFile)
        put("linked_at", linkedAt)
        put("linked_epoch", linkedEpoch)
    }

    companion object {
        fun fromJson(obj: JSONObject?): LinkedEbookInfo? {
            if (obj == null) return null
            val unlinked = obj.optBoolean("unlinked", false)
            val bid = obj.optString("book_item_id", "")
            if (!unlinked && bid.isBlank()) return null
            return LinkedEbookInfo(
                unlinked = unlinked,
                mode = obj.optString("mode", if (unlinked) "unlinked" else "auto"),
                bookItemId = bid,
                bookTitle = obj.optString("book_title", ""),
                bookAuthors = obj.optString("book_authors", ""),
                epubFileId = obj.optString("epub_file_id", ""),
                epubFileName = obj.optString("epub_file_name", ""),
                epubFilePath = obj.optString("epub_file_path", ""),
                moonPoFile = obj.optString("moon_po_file", ""),
                linkedAt = obj.optString("linked_at", ""),
                linkedEpoch = obj.optDouble("linked_epoch", 0.0).takeIf { !it.isNaN() } ?: 0.0,
            )
        }
    }
}

data class EbookFileOption(
    val fileId: String,
    val fileName: String,
    val filePath: String = "",
    val fileFormat: String = "EPUB",
    val fileSizeMb: Double = 0.0,
) {
    companion object {
        fun fromJson(obj: JSONObject): EbookFileOption = EbookFileOption(
            fileId = obj.optString("file_id", ""),
            fileName = obj.optString("file_name", ""),
            filePath = obj.optString("file_path", ""),
            fileFormat = obj.optString("file_format", "EPUB"),
            fileSizeMb = obj.optDouble("file_size_mb", 0.0).takeIf { !it.isNaN() } ?: 0.0,
        )
    }
}

data class MoonPoOption(
    val poFile: String,
    val pct: Double = 0.0,
) {
    companion object {
        fun fromJson(obj: JSONObject): MoonPoOption = MoonPoOption(
            poFile = obj.optString("po_file", ""),
            pct = obj.optDouble("pct", 0.0).takeIf { !it.isNaN() } ?: 0.0,
        )
    }
}

data class EbookLinkCandidate(
    val bookItemId: String,
    val title: String,
    val authors: String = "",
    val files: List<EbookFileOption> = emptyList(),
    val matchedPoFiles: List<MoonPoOption> = emptyList(),
    val defaultPoFile: String = "",
) {
    companion object {
        fun fromJson(obj: JSONObject): EbookLinkCandidate {
            val fArr = obj.optJSONArray("files") ?: JSONArray()
            val files = buildList {
                for (i in 0 until fArr.length()) {
                    fArr.optJSONObject(i)?.let { add(EbookFileOption.fromJson(it)) }
                }
            }
            val pArr = obj.optJSONArray("matched_po_files") ?: JSONArray()
            val pos = buildList {
                for (i in 0 until pArr.length()) {
                    pArr.optJSONObject(i)?.let { add(MoonPoOption.fromJson(it)) }
                }
            }
            return EbookLinkCandidate(
                bookItemId = obj.optString("book_item_id", ""),
                title = obj.optString("title", ""),
                authors = obj.optString("authors", ""),
                files = files,
                matchedPoFiles = pos,
                defaultPoFile = obj.optString("default_po_file", ""),
            )
        }
    }
}

data class EbookLinkSearchResult(
    val query: String = "",
    val candidates: List<EbookLinkCandidate> = emptyList(),
    val moonPoFiles: List<MoonPoOption> = emptyList(),
)

fun mergeLinkedEbookInfos(a: LinkedEbookInfo?, b: LinkedEbookInfo?): LinkedEbookInfo? {
    if (a == null) return b
    if (b == null) return a
    if (kotlin.math.abs(b.linkedEpoch - a.linkedEpoch) > 0.5) {
        return if (b.linkedEpoch > a.linkedEpoch) b else a
    }
    val pa = if (a.mode == "manual" || a.unlinked) 2 else 1
    val pb = if (b.mode == "manual" || b.unlinked) 2 else 1
    return if (pb > pa) b else a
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
    val linkedEbook: LinkedEbookInfo? = null,
    val isFinished: Boolean = false,
    val updatedEpoch: Double = 0.0,
    val dirtyForSync: Boolean = false,
) {
    val effectivelyFinished: Boolean
        get() = isFinished || progressPct >= 98.5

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
        put("bookmarks", JSONArray().apply {
            bookmarks
                .sortedWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })
                .take(MAX_BOOKMARKS_PER_BOOK)
                .forEach { put(it.toJson()) }
        })
        put("deleted_bookmark_ids", JSONArray().apply { deletedBookmarkIds.takeLast(100).forEach { put(it) } })
        if (linkedEbook != null) {
            put("linked_ebook", linkedEbook.toJson())
        }
        put("is_finished", isFinished)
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
                bookmarks = pins
                    .sortedWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })
                    .take(MAX_BOOKMARKS_PER_BOOK),
                deletedBookmarkIds = dels,
                linkedEbook = LinkedEbookInfo.fromJson(obj.optJSONObject("linked_ebook")),
                isFinished = obj.optBoolean("is_finished", false),
                updatedEpoch = obj.optDouble("updated_epoch", 0.0),
            )
        }
    }
}

data class ShelfCount(
    val name: String,
    val count: Int,
)

data class AudiobookShelvesSummary(
    val totalAudiobooks: Int = 0,
    val interestingCount: Int = 0,
    val new7dCount: Int = 0,
    val new30dCount: Int = 0,
    val tagShelves: List<ShelfCount> = emptyList(),
    val topAuthors: List<ShelfCount> = emptyList(),
    val topPublishers: List<ShelfCount> = emptyList(),
)

data class BookmarkSyncHistoryEntry(
    val id: Int,
    val mode: String,
    val sourceDevice: String,
    val targetPct: Double,
    val beforeAudioPct: Double,
    val beforeEbookPct: Double,
    val afterAudioPct: Double,
    val afterEbookPct: Double,
    val summary: String,
    val reverted: Boolean,
    val createdAt: String,
)

data class BookmarkSyncStatus(
    val hasPair: Boolean = false,
    val isUnlinked: Boolean = false,
    val audioItemId: String = "",
    val bookItemId: String = "",
    val audioTitle: String = "",
    val bookTitle: String = "",
    val bookAuthors: String = "",
    val linkedEbook: LinkedEbookInfo? = null,
    val attachedFiles: List<EbookFileOption> = emptyList(),
    val candidatePoFiles: List<MoonPoOption> = emptyList(),
    val audioPct: Double = 0.0,
    val audioLabel: String = "",
    val ebookPct: Double = 0.0,
    val ebookLabel: String = "",
    val hasEbookPo: Boolean = false,
    val ebookPoFile: String = "",
    val moonIsAhead: Boolean = false,
    val audioIsAhead: Boolean = false,
    val diffPct: Double = 0.0,
    val furthestSource: String = "none",
    val furthestPct: Double = 0.0,
    val history: List<BookmarkSyncHistoryEntry> = emptyList(),
) {
    companion object {
        fun fromJson(obj: JSONObject?): BookmarkSyncStatus? {
            if (obj == null) return null
            val linked = LinkedEbookInfo.fromJson(obj.optJSONObject("linked_ebook"))
            val unlinked = obj.optBoolean("is_unlinked", linked?.unlinked == true)
            if (!obj.optBoolean("has_pair", false)) {
                return BookmarkSyncStatus(
                    hasPair = false,
                    isUnlinked = unlinked,
                    audioItemId = obj.optString("audio_item_id", ""),
                    audioTitle = obj.optString("audio_title", ""),
                    linkedEbook = linked,
                )
            }
            val ab = obj.optJSONObject("audio")
            val eb = obj.optJSONObject("ebook")
            val filesArr = obj.optJSONArray("attached_files") ?: JSONArray()
            val attFiles = buildList {
                for (i in 0 until filesArr.length()) {
                    filesArr.optJSONObject(i)?.let { add(EbookFileOption.fromJson(it)) }
                }
            }
            val poArr = obj.optJSONArray("candidate_po_files") ?: JSONArray()
            val candPos = buildList {
                for (i in 0 until poArr.length()) {
                    poArr.optJSONObject(i)?.let { add(MoonPoOption.fromJson(it)) }
                }
            }
            val histArr = obj.optJSONArray("history") ?: JSONArray()
            val hist = buildList {
                for (i in 0 until histArr.length()) {
                    val h = histArr.optJSONObject(i) ?: continue
                    add(
                        BookmarkSyncHistoryEntry(
                            id = h.optInt("id", 0),
                            mode = h.optString("mode", ""),
                            sourceDevice = h.optString("source_device", "web"),
                            targetPct = h.optDouble("target_pct", 0.0),
                            beforeAudioPct = h.optDouble("before_audio_pct", 0.0),
                            beforeEbookPct = h.optDouble("before_ebook_pct", 0.0),
                            afterAudioPct = h.optDouble("after_audio_pct", 0.0),
                            afterEbookPct = h.optDouble("after_ebook_pct", 0.0),
                            summary = h.optString("summary", ""),
                            reverted = h.optBoolean("reverted", false),
                            createdAt = h.optString("created_at", ""),
                        )
                    )
                }
            }
            return BookmarkSyncStatus(
                hasPair = true,
                isUnlinked = false,
                audioItemId = obj.optString("audio_item_id", ""),
                bookItemId = obj.optString("book_item_id", ""),
                audioTitle = obj.optString("audio_title", ""),
                bookTitle = obj.optString("book_title", ""),
                bookAuthors = obj.optString("book_authors", linked?.bookAuthors.orEmpty()),
                linkedEbook = linked,
                attachedFiles = attFiles,
                candidatePoFiles = candPos,
                audioPct = ab?.optDouble("pct", 0.0) ?: 0.0,
                audioLabel = ab?.optString("label", "") ?: "",
                ebookPct = eb?.optDouble("pct", 0.0) ?: 0.0,
                ebookLabel = eb?.optString("label", "") ?: "",
                hasEbookPo = eb?.optBoolean("has_po", false) ?: false,
                ebookPoFile = eb?.optString("po_file", "") ?: "",
                moonIsAhead = obj.optBoolean("moon_is_ahead", false),
                audioIsAhead = obj.optBoolean("audio_is_ahead", false),
                diffPct = obj.optDouble("diff_pct", 0.0),
                furthestSource = obj.optString("furthest_source", "none"),
                furthestPct = obj.optDouble("furthest_pct", 0.0),
                history = hist,
            )
        }
    }
}

data class BookmarkSyncResult(
    val ok: Boolean,
    val movedAudio: Boolean = false,
    val movedEbook: Boolean = false,
    val newChapterIndex: Int = 0,
    val newPositionSec: Double = 0.0,
    val message: String = "",
    val status: BookmarkSyncStatus? = null,
)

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
    val isInteresting: Boolean = false,
    val tags: List<String> = emptyList(),
    val descriptionSnippet: String = "",
    val pubYear: Int? = null,
    val addedDate: String = "",
    val bookmarkSync: BookmarkSyncStatus? = null,
    val serverChapterCount: Int = 0,
    val sceneIllustrations: List<SceneIllustration> = emptyList(),
)

data class HiddenPhoneBook(
    val id: String,
    val webdavKey: String,
    val title: String,
    val authors: String = "",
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

data class ReadToMeJob(
    val id: Int,
    val bookItemId: String,
    val audiobookItemId: String,
    val title: String,
    val authors: String,
    val voice: String,
    val rate: String,
    val outputDir: String,
    val status: String,
    val totalChapters: Int,
    val completedChapters: Int,
    val progressPct: Double,
    val currentChapterTitle: String,
    val errorMessage: String,
    val createdAt: String,
    val updatedAt: String,
    val queuePosition: Int = 0,
) {
    val isActivelyConverting: Boolean
        get() = status == "synthesizing" || status == "extracting" || (status == "queued" && queuePosition == 0)
    val isRunningOrQueued: Boolean
        get() = status in setOf("queued", "extracting", "synthesizing")

    companion object {
        fun fromJson(obj: JSONObject): ReadToMeJob = ReadToMeJob(
            id = obj.optInt("id", 0),
            bookItemId = obj.optString("book_item_id", ""),
            audiobookItemId = obj.optString("audiobook_item_id", ""),
            title = obj.optString("title", "Untitled"),
            authors = obj.optString("authors", ""),
            voice = obj.optString("voice", "en-US-AndrewNeural"),
            rate = obj.optString("rate", "+0%"),
            outputDir = obj.optString("output_dir", ""),
            status = obj.optString("status", "queued"),
            totalChapters = obj.optInt("total_chapters", 0),
            completedChapters = obj.optInt("completed_chapters", 0),
            progressPct = obj.optDouble("progress_pct", 0.0).takeIf { !it.isNaN() } ?: 0.0,
            currentChapterTitle = obj.optString("current_chapter_title", ""),
            errorMessage = obj.optString("error_message", ""),
            createdAt = obj.optString("created_at", ""),
            updatedAt = obj.optString("updated_at", ""),
            queuePosition = obj.optInt("queue_position", 0),
        )
    }
}

data class ReadToMeQueueState(
    val activeQueue: List<ReadToMeJob> = emptyList(),
    val recentJobs: List<ReadToMeJob> = emptyList(),
    val isLoading: Boolean = false,
    val error: String? = null,
) {
    val currentConverting: ReadToMeJob?
        get() = activeQueue.firstOrNull { it.isActivelyConverting } ?: activeQueue.firstOrNull()
    val waitingJobs: List<ReadToMeJob>
        get() {
            val cur = currentConverting
            return activeQueue.filter { cur == null || it.id != cur.id }
        }
    val historyJobs: List<ReadToMeJob>
        get() = recentJobs.filterNot { it.isRunningOrQueued }
}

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

fun formatBookmarkDateTime(createdAt: String): String {
    val raw = createdAt.trim()
    if (raw.isBlank()) return ""
    val patterns = listOf(
        "yyyy-MM-dd HH:mm:ss",
        "yyyy-MM-dd'T'HH:mm:ss'Z'",
        "yyyy-MM-dd'T'HH:mm:ss",
        "yyyy-MM-dd HH:mm",
    )
    for (pat in patterns) {
        try {
            val parser = SimpleDateFormat(pat, Locale.US).apply { isLenient = false }
            val dt = parser.parse(raw.substringBefore('.'))
            if (dt != null) {
                return SimpleDateFormat("MMM d, yyyy • h:mm a", Locale.getDefault()).format(dt)
            }
        } catch (_: Exception) {
            // Try next format
        }
    }
    return raw
}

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
    mergedPins.sortWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })

    return primary.copy(
        bookKey = primary.bookKey.ifBlank { secondary.bookKey },
        catalogItemId = primary.catalogItemId.ifBlank { secondary.catalogItemId },
        title = primary.title.ifBlank { secondary.title },
        authors = primary.authors.ifBlank { secondary.authors },
        filePath = primary.filePath.ifBlank { secondary.filePath },
        totalDurationSec = if (primary.totalDurationSec > 0) primary.totalDurationSec else secondary.totalDurationSec,
        bookmarks = mergedPins.take(MAX_BOOKMARKS_PER_BOOK),
        deletedBookmarkIds = deletedSet.toList().takeLast(100),
        linkedEbook = mergeLinkedEbookInfos(local.linkedEbook, remote.linkedEbook),
        isFinished = primary.isFinished,
        updatedEpoch = maxOf(local.updatedEpoch, remote.updatedEpoch),
        dirtyForSync = false,
    )
}
