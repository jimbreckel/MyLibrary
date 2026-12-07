package com.mylibrary.audiobook.data

import android.content.Context
import android.net.Uri
import android.os.Environment
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap

class AudiobookDownloader(
    private val context: Context,
    private val apiClient: MyLibraryApiClient,
) {
    private val rootDir: File
        get() {
            val base = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: context.filesDir
            return File(base, "MyLibraryAudiobooks").apply { mkdirs() }
        }

    private val _activeDownloads = MutableStateFlow<Map<String, DownloadProgress>>(emptyMap())
    val activeDownloads: StateFlow<Map<String, DownloadProgress>> = _activeDownloads.asStateFlow()

    private val jobs = ConcurrentHashMap<String, Job>()

    fun bookDir(bookId: String): File {
        val safe = bookId.replace(Regex("[^a-zA-Z0-9._-]+"), "_")
        return File(rootDir, safe)
    }

    fun isDownloaded(bookId: String): Boolean =
        File(bookDir(bookId), "manifest.json").exists()

    fun downloadedBookIds(): Set<String> =
        rootDir.listFiles()
            ?.filter { it.isDirectory && File(it, "manifest.json").exists() }
            ?.map { it.name }
            ?.toSet()
            ?: emptySet()

    fun listDownloadedBooks(localBookmarks: Map<String, BookmarkState> = emptyMap()): List<Audiobook> {
        val out = mutableListOf<Audiobook>()
        rootDir.listFiles()?.forEach { dir ->
            if (!dir.isDirectory) return@forEach
            val manifest = File(dir, "manifest.json")
            if (!manifest.exists()) return@forEach
            try {
                val obj = JSONObject(manifest.readText(Charsets.UTF_8))
                val id = obj.optString("id", dir.name)
                val title = obj.optString("title", dir.name)
                val wkey = obj.optString("webdav_key", "").ifBlank {
                    computeWebDavBookKey(title = title, filePath = obj.optString("dir_path", ""), itemId = id)
                }
                val chArr = obj.optJSONArray("chapters") ?: JSONArray()
                val rawChapters = buildList {
                    for (i in 0 until chArr.length()) {
                        val c = chArr.getJSONObject(i)
                        val localFile = File(dir, c.optString("local_file", ""))
                        if (localFile.exists()) {
                            add(
                                AudiobookChapter(
                                    index = c.optInt("index", i),
                                    title = c.optString("title", "Chapter ${i + 1}"),
                                    fileName = c.optString("file_name", localFile.name),
                                    uri = Uri.fromFile(localFile).toString(),
                                    durationSec = c.optDouble("duration_sec", 0.0),
                                    sizeBytes = localFile.length(),
                                    startMs = c.optLong("start_ms", 0L),
                                    endMs = c.optLong("end_ms", -1L),
                                )
                            )
                        }
                    }
                }
                // Expand single-file .m4b/.m4a/.mp4 downloads into their internal chapter markers
                val chapters = if (rawChapters.size == 1 && rawChapters[0].fileName.substringAfterLast('.', "").lowercase() in setOf("m4b", "m4a", "mp4")) {
                    val only = rawChapters[0]
                    val parsed = M4bChapterParser.parseChapters(context, only.uri, (only.durationSec * 1000.0).toLong())
                    if (parsed.size >= 2) {
                        parsed.mapIndexed { idx, pc ->
                            AudiobookChapter(
                                index = idx,
                                title = pc.title,
                                fileName = only.fileName,
                                uri = only.uri,
                                durationSec = ((pc.endMs - pc.startMs).coerceAtLeast(1000L)) / 1000.0,
                                sizeBytes = only.sizeBytes,
                                startMs = pc.startMs,
                                endMs = pc.endMs,
                            )
                        }
                    } else rawChapters
                } else rawChapters
                val pdfArr = obj.optJSONArray("companion_pdfs") ?: JSONArray()
                val pdfs = buildList {
                    for (i in 0 until pdfArr.length()) {
                        val p = pdfArr.getJSONObject(i)
                        val localPdf = File(dir, p.optString("local_file", ""))
                        if (localPdf.exists()) {
                            add(CompanionPdf(p.optString("file_name", localPdf.name), Uri.fromFile(localPdf).toString()))
                        }
                    }
                }
                val coverFile = File(dir, "cover.jpg")
                val coverUri = if (coverFile.exists()) Uri.fromFile(coverFile).toString() else obj.optString("cover_url", "").ifBlank { null }

                if (chapters.isNotEmpty()) {
                    out.add(
                        Audiobook(
                            id = id,
                            webdavKey = wkey,
                            title = title,
                            authors = obj.optString("authors", ""),
                            publisher = obj.optString("publisher", ""),
                            asin = obj.optString("asin", ""),
                            coverUrl = coverUri,
                            dirPath = obj.optString("dir_path", dir.absolutePath),
                            source = AudiobookSource.MYLIBRARY_DOWNLOADED,
                            totalDurationSec = obj.optDouble("total_duration_sec", chapters.sumOf { it.durationSec }),
                            totalSizeBytes = chapters.distinctBy { it.uri }.sumOf { it.sizeBytes },
                            chapters = chapters,
                            companionPdfs = pdfs,
                            bookmarkState = localBookmarks[wkey],
                            isDownloaded = true,
                        )
                    )
                }
            } catch (_: Exception) {
            }
        }
        return out.sortedByDescending { it.bookmarkState?.updatedEpoch ?: 0.0 }
    }

    fun startDownload(
        scope: CoroutineScope,
        bookSummary: Audiobook,
        onCompleted: () -> Unit,
    ) {
        if (jobs.containsKey(bookSummary.id)) return
        val job = scope.launch(Dispatchers.IO) {
            try {
                _activeDownloads.update {
                    it + (bookSummary.id to DownloadProgress(bookSummary.id, bookSummary.title, 0, 1, 0L, 0L))
                }
                val detail = if (bookSummary.chapters.isNotEmpty()) {
                    bookSummary
                } else {
                    apiClient.fetchAudiobookDetail(bookSummary.id).getOrThrow()
                }
                val dir = bookDir(detail.id).apply { mkdirs() }
                val totalBytes = detail.chapters.sumOf { it.sizeBytes.coerceAtLeast(0L) }
                var downloadedBytes = 0L

                // Download cover art
                if (!detail.coverUrl.isNullOrBlank()) {
                    runCatching {
                        downloadFile(detail.coverUrl, File(dir, "cover.jpg")) {}
                    }
                }

                // Download all chapters
                val chaptersJson = JSONArray()
                detail.chapters.forEachIndexed { idx, ch ->
                    val ext = ch.fileName.substringAfterLast('.', "m4b").lowercase().take(8)
                    val localName = String.format("ch_%04d.%s", idx, ext)
                    val dest = File(dir, localName)
                    val tmp = File(dir, "$localName.part")
                    var chBytes = 0L
                    downloadFile(ch.uri, tmp) { delta ->
                        chBytes += delta
                        downloadedBytes += delta
                        _activeDownloads.update { map ->
                            map + (detail.id to DownloadProgress(
                                bookId = detail.id,
                                title = detail.title,
                                currentChapter = idx + 1,
                                totalChapters = detail.chapters.size,
                                bytesDownloaded = downloadedBytes,
                                totalBytes = totalBytes,
                            ))
                        }
                    }
                    if (dest.exists()) dest.delete()
                    tmp.renameTo(dest)
                    chaptersJson.put(JSONObject().apply {
                        put("index", ch.index)
                        put("title", ch.title)
                        put("file_name", ch.fileName)
                        put("local_file", localName)
                        put("duration_sec", ch.durationSec)
                        put("size", dest.length())
                    })
                }

                // Download companion PDFs
                val pdfsJson = JSONArray()
                detail.companionPdfs.forEachIndexed { idx, pdf ->
                    val localName = "companion_$idx.pdf"
                    runCatching {
                        downloadFile(pdf.urlOrUri, File(dir, localName)) {}
                        pdfsJson.put(JSONObject().apply {
                            put("file_name", pdf.fileName)
                            put("local_file", localName)
                        })
                    }
                }

                // Write manifest.json atomically
                val manifestObj = JSONObject().apply {
                    put("id", detail.id)
                    put("webdav_key", detail.webdavKey)
                    put("title", detail.title)
                    put("authors", detail.authors)
                    put("publisher", detail.publisher)
                    put("asin", detail.asin)
                    put("dir_path", detail.dirPath)
                    put("cover_url", detail.coverUrl ?: "")
                    put("total_duration_sec", detail.totalDurationSec)
                    put("chapters", chaptersJson)
                    put("companion_pdfs", pdfsJson)
                }
                val manifestTmp = File(dir, "manifest.json.tmp")
                manifestTmp.writeText(manifestObj.toString(2), Charsets.UTF_8)
                manifestTmp.renameTo(File(dir, "manifest.json"))

                _activeDownloads.update { it - detail.id }
                onCompleted()
            } catch (ce: CancellationException) {
                _activeDownloads.update { it - bookSummary.id }
                throw ce
            } catch (e: Exception) {
                _activeDownloads.update {
                    it + (bookSummary.id to DownloadProgress(
                        bookId = bookSummary.id,
                        title = bookSummary.title,
                        currentChapter = 0,
                        totalChapters = 1,
                        bytesDownloaded = 0L,
                        totalBytes = 0L,
                        isFailed = true,
                        errorMessage = e.message ?: "Download failed",
                    ))
                }
            } finally {
                jobs.remove(bookSummary.id)
            }
        }
        jobs[bookSummary.id] = job
    }

    fun cancelDownload(bookId: String) {
        jobs.remove(bookId)?.cancel()
        _activeDownloads.update { it - bookId }
    }

    fun deleteDownload(bookId: String) {
        cancelDownload(bookId)
        bookDir(bookId).deleteRecursively()
    }

    fun totalStorageBytes(): Long =
        rootDir.walkTopDown().filter { it.isFile }.sumOf { it.length() }

    private fun downloadFile(url: String, dest: File, onBytes: (Long) -> Unit) {
        val req = Request.Builder().url(url).get().build()
        apiClient.httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("Download HTTP ${resp.code}")
            val body = resp.body ?: throw IOException("Empty response body")
            body.byteStream().use { input ->
                FileOutputStream(dest).use { output ->
                    val buf = ByteArray(65536)
                    var read: Int
                    while (input.read(buf).also { read = it } != -1) {
                        output.write(buf, 0, read)
                        onBytes(read.toLong())
                    }
                }
            }
        }
    }
}
