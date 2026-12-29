package com.mylibrary.audiobook.data

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Environment
import androidx.documentfile.provider.DocumentFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/**
 * Discovers local audiobooks sitting inside Android's `Downloads` folder or any user-picked
 * Storage Access Framework (SAF) directory so they play with the exact same player controls,
 * sleep timer, and WebDAV bookmark sync as MyLibrary streamed audiobooks.
 */
class LocalDownloadsScanner(
    private val context: Context,
    private val settingsStore: SettingsStore,
) {
    private val audioExts = setOf("m4b", "m4a", "mp3", "opus", "ogg", "flac", "aac", "wav")

    private fun isAudioName(name: String?): Boolean {
        if (name.isNullOrBlank()) return false
        val ext = name.substringAfterLast('.', "").lowercase()
        return ext in audioExts
    }

    private fun naturalSortKey(s: String): String =
        Regex("\\d+").replace(s.lowercase()) { m -> m.value.padStart(8, '0') }

    suspend fun scanLocalDownloads(localBookmarks: Map<String, BookmarkState>): List<Audiobook> =
        withContext(Dispatchers.IO) {
            val found = mutableListOf<Audiobook>()
            val seenKeys = HashSet<String>()

            // 1. Scan user-picked SAF folders (e.g. Android Downloads or Audiobooks folder)
            for (uriStr in settingsStore.current.localFolderUris) {
                runCatching {
                    val root = DocumentFile.fromTreeUri(context, Uri.parse(uriStr)) ?: return@runCatching
                    scanDocumentFolder(root, localBookmarks, found, seenKeys)
                }
            }

            // 2. Also scan public Downloads folder directly when storage/audio permission is granted
            runCatching {
                val pubDownloads = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                if (pubDownloads != null && pubDownloads.exists() && pubDownloads.canRead()) {
                    scanFileSystemFolder(pubDownloads, localBookmarks, found, seenKeys)
                }
            }

            found
                .filterNot { settingsStore.current.isBookHidden(it) }
                .sortedWith(
                    compareByDescending<Audiobook> { it.bookmarkState?.updatedEpoch ?: 0.0 }
                        .thenBy { it.title.lowercase() }
                )
        }

    /**
     * Best-effort deletion of local phone audio files (`file://` or SAF `content://`) for a `LOCAL_DOWNLOADS` book.
     */
    suspend fun deleteLocalPhoneBookFiles(book: Audiobook): Boolean = withContext(Dispatchers.IO) {
        var deletedAny = false
        if (book.dirPath.startsWith("/")) {
            runCatching {
                val target = File(book.dirPath)
                if (target.exists() && target.deleteRecursively()) {
                    deletedAny = true
                }
            }
        }
        book.chapters.map { it.uri }.distinct().forEach { uriStr ->
            runCatching {
                val u = Uri.parse(uriStr)
                when (u.scheme?.lowercase()) {
                    "file" -> {
                        val f = File(u.path ?: return@runCatching)
                        if (f.exists() && f.delete()) deletedAny = true
                    }
                    "content" -> {
                        val df = DocumentFile.fromSingleUri(context, u)
                        if (df != null && df.exists() && df.delete()) deletedAny = true
                    }
                }
            }
        }
        deletedAny
    }

    private fun scanDocumentFolder(
        root: DocumentFile,
        localBookmarks: Map<String, BookmarkState>,
        out: MutableList<Audiobook>,
        seenKeys: MutableSet<String>,
    ) {
        val children = root.listFiles()
        val directAudio = children.filter { it.isFile && isAudioName(it.name) }
            .sortedBy { naturalSortKey(it.name ?: "") }
        val subDirs = children.filter { it.isDirectory }

        // If this folder itself contains multiple loose audio files (e.g. an audiobook folder picked directly)
        if (directAudio.size > 1 && subDirs.isEmpty()) {
            buildBookFromDocumentFiles(
                folderName = root.name ?: "Downloaded Audiobook",
                files = directAudio,
                coverUri = children.firstOrNull { isImageName(it.name) }?.uri?.toString(),
                localBookmarks = localBookmarks,
            )?.let { book ->
                if (seenKeys.add(book.id)) out.add(book)
            }
            return
        }

        // Single standalone audio files sitting directly inside Downloads (e.g. Book.m4b)
        for (af in directAudio) {
            buildBookFromDocumentFiles(
                folderName = (af.name ?: "Audiobook").substringBeforeLast('.'),
                files = listOf(af),
                coverUri = null,
                localBookmarks = localBookmarks,
            )?.let { book ->
                if (seenKeys.add(book.id)) out.add(book)
            }
        }

        // Each subfolder containing audio files is treated as one multi-chapter audiobook
        for (sub in subDirs) {
            val subChildren = sub.listFiles()
            val subAudio = subChildren.filter { it.isFile && isAudioName(it.name) }
                .sortedBy { naturalSortKey(it.name ?: "") }
            if (subAudio.isNotEmpty()) {
                val cover = subChildren.firstOrNull { isImageName(it.name) }?.uri?.toString()
                buildBookFromDocumentFiles(
                    folderName = sub.name ?: "Audiobook",
                    files = subAudio,
                    coverUri = cover,
                    localBookmarks = localBookmarks,
                )?.let { book ->
                    if (seenKeys.add(book.id)) out.add(book)
                }
            }
        }
    }

    private fun scanFileSystemFolder(
        root: File,
        localBookmarks: Map<String, BookmarkState>,
        out: MutableList<Audiobook>,
        seenKeys: MutableSet<String>,
    ) {
        val children = root.listFiles() ?: return
        val directAudio = children.filter { it.isFile && isAudioName(it.name) }
            .sortedBy { naturalSortKey(it.name) }
        for (f in directAudio) {
            val title = f.nameWithoutExtension
            val wkey = computeWebDavBookKey(title = title, filePath = f.absolutePath)
            val id = "local_fs_$wkey"
            if (!seenKeys.add(id)) continue
            val (metaTitle, metaAuthor, durSec) = readMetaFromUri(Uri.fromFile(f))
            val uriStr = Uri.fromFile(f).toString()
            val chapters = expandSingleFileChapters(
                fileName = f.name,
                uriStr = uriStr,
                fallbackTitle = metaTitle.ifBlank { title },
                durSec = durSec,
                sizeBytes = f.length(),
            )
            out.add(
                Audiobook(
                    id = id,
                    webdavKey = wkey,
                    title = metaTitle.ifBlank { title },
                    authors = metaAuthor,
                    coverUrl = null,
                    dirPath = f.absolutePath,
                    source = AudiobookSource.LOCAL_DOWNLOADS,
                    totalDurationSec = durSec.takeIf { it > 0.0 } ?: chapters.sumOf { it.durationSec },
                    totalSizeBytes = f.length(),
                    chapters = chapters,
                    bookmarkState = localBookmarks[wkey],
                    isDownloaded = true,
                )
            )
        }

        for (sub in children.filter { it.isDirectory && !it.name.startsWith(".") }) {
            val subFiles = sub.listFiles() ?: continue
            val subAudio = subFiles.filter { it.isFile && isAudioName(it.name) }
                .sortedBy { naturalSortKey(it.name) }
            if (subAudio.isEmpty()) continue
            val wkey = computeWebDavBookKey(title = sub.name, filePath = sub.absolutePath)
            val id = "local_fs_$wkey"
            if (!seenKeys.add(id)) continue
            var bookTitle = sub.name
            var bookAuthor = ""
            val rawChapters = subAudio.mapIndexed { idx, af ->
                val (mt, ma, dur) = readMetaFromUri(Uri.fromFile(af))
                if (idx == 0 && ma.isNotBlank()) bookAuthor = ma
                if (subAudio.size == 1 && mt.isNotBlank()) bookTitle = mt
                AudiobookChapter(
                    index = idx,
                    title = mt.ifBlank { af.nameWithoutExtension },
                    fileName = af.name,
                    uri = Uri.fromFile(af).toString(),
                    durationSec = dur,
                    sizeBytes = af.length(),
                )
            }
            val chapters = if (rawChapters.size == 1) {
                val only = rawChapters[0]
                expandSingleFileChapters(only.fileName, only.uri, only.title, only.durationSec, only.sizeBytes)
            } else rawChapters
            val cover = subFiles.firstOrNull { it.isFile && isImageName(it.name) }?.let { Uri.fromFile(it).toString() }
            val pdfs = subFiles.filter { it.isFile && it.extension.equals("pdf", true) }
                .map { CompanionPdf(it.name, Uri.fromFile(it).toString()) }
            out.add(
                Audiobook(
                    id = id,
                    webdavKey = wkey,
                    title = bookTitle,
                    authors = bookAuthor,
                    coverUrl = cover,
                    dirPath = sub.absolutePath,
                    source = AudiobookSource.LOCAL_DOWNLOADS,
                    totalDurationSec = chapters.sumOf { it.durationSec },
                    totalSizeBytes = chapters.sumOf { it.sizeBytes },
                    chapters = chapters,
                    companionPdfs = pdfs,
                    bookmarkState = localBookmarks[wkey],
                    isDownloaded = true,
                )
            )
        }
    }

    private fun buildBookFromDocumentFiles(
        folderName: String,
        files: List<DocumentFile>,
        coverUri: String?,
        localBookmarks: Map<String, BookmarkState>,
    ): Audiobook? {
        if (files.isEmpty()) return null
        val wkey = computeWebDavBookKey(title = folderName, filePath = folderName)
        var bookTitle = folderName
        var bookAuthor = ""
        val rawChapters = files.mapIndexed { idx, df ->
            val (mt, ma, dur) = readMetaFromUri(df.uri)
            if (idx == 0 && ma.isNotBlank()) bookAuthor = ma
            if (files.size == 1 && mt.isNotBlank()) bookTitle = mt
            val fname = df.name ?: "Chapter ${idx + 1}"
            AudiobookChapter(
                index = idx,
                title = mt.ifBlank { fname.substringBeforeLast('.') },
                fileName = fname,
                uri = df.uri.toString(),
                durationSec = dur,
                sizeBytes = df.length(),
            )
        }
        val chapters = if (rawChapters.size == 1) {
            val only = rawChapters[0]
            expandSingleFileChapters(only.fileName, only.uri, only.title, only.durationSec, only.sizeBytes)
        } else rawChapters
        return Audiobook(
            id = "local_saf_$wkey",
            webdavKey = wkey,
            title = bookTitle,
            authors = bookAuthor,
            coverUrl = coverUri,
            dirPath = folderName,
            source = AudiobookSource.LOCAL_DOWNLOADS,
            totalDurationSec = chapters.sumOf { it.durationSec },
            totalSizeBytes = files.sumOf { it.length() },
            chapters = chapters,
            bookmarkState = localBookmarks[wkey],
            isDownloaded = true,
        )
    }

    private fun expandSingleFileChapters(
        fileName: String,
        uriStr: String,
        fallbackTitle: String,
        durSec: Double,
        sizeBytes: Long,
    ): List<AudiobookChapter> {
        val ext = fileName.substringAfterLast('.', "").lowercase()
        if (ext in setOf("m4b", "m4a", "mp4")) {
            val parsed = M4bChapterParser.parseChapters(context, uriStr, (durSec * 1000.0).toLong())
            if (parsed.size >= 2) {
                return parsed.mapIndexed { idx, pc ->
                    AudiobookChapter(
                        index = idx,
                        title = pc.title,
                        fileName = fileName,
                        uri = uriStr,
                        durationSec = ((pc.endMs - pc.startMs).coerceAtLeast(1000L)) / 1000.0,
                        sizeBytes = sizeBytes,
                        startMs = pc.startMs,
                        endMs = pc.endMs,
                    )
                }
            }
        }
        return listOf(
            AudiobookChapter(
                index = 0,
                title = fallbackTitle,
                fileName = fileName,
                uri = uriStr,
                durationSec = durSec,
                sizeBytes = sizeBytes,
            )
        )
    }

    private fun isImageName(name: String?): Boolean {
        val ext = name?.substringAfterLast('.', "")?.lowercase() ?: return false
        return ext in setOf("jpg", "jpeg", "png", "webp")
    }

    private fun readMetaFromUri(uri: Uri): Triple<String, String, Double> {
        val mmr = MediaMetadataRetriever()
        return try {
            mmr.setDataSource(context, uri)
            val title = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE)
                ?: mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUM)
                ?: ""
            val author = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST)
                ?: mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUMARTIST)
                ?: mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_AUTHOR)
                ?: ""
            val durMs = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0L
            Triple(title.trim(), author.trim(), durMs / 1000.0)
        } catch (_: Exception) {
            Triple("", "", 0.0)
        } finally {
            runCatching { mmr.release() }
        }
    }
}
