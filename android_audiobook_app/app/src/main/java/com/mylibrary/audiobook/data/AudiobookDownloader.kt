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
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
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
    private val manifestMutex = Mutex()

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

                val scArr = obj.optJSONArray("scene_illustrations") ?: JSONArray()
                val scenes = buildList {
                    for (i in 0 until scArr.length()) {
                        val s = scArr.optJSONObject(i) ?: continue
                        val localRel = s.optString("local_file", "")
                        val localSceneFile = if (localRel.isNotBlank()) File(dir, localRel) else null
                        val remoteUrl = s.optString("remote_url", s.optString("image_url", ""))
                        val resolvedUrl = when {
                            localSceneFile != null && localSceneFile.exists() && localSceneFile.length() > 0L ->
                                Uri.fromFile(localSceneFile).toString()
                            remoteUrl.isNotBlank() -> remoteUrl
                            else -> ""
                        }
                        if (resolvedUrl.isNotBlank()) {
                            add(
                                SceneIllustration(
                                    id = s.optString("id", "scene_${i + 1}"),
                                    order = s.optInt("order", i + 1),
                                    caption = s.optString("caption", ""),
                                    chapterIndex = s.optInt("chapter_index", 0),
                                    positionSec = s.optDouble("position_sec", 0.0),
                                    totalElapsedSec = s.optDouble("total_elapsed_sec", 0.0),
                                    bookPct = s.optDouble("book_pct", 0.0),
                                    imageUrl = resolvedUrl,
                                )
                            )
                        }
                    }
                }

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
                            serverChapterCount = obj.optInt("server_chapter_count", chapters.size),
                            sceneIllustrations = scenes,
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

                // Download AI scene illustrations for offline playback
                val scenesJson = cacheScenesIntoDir(dir, detail.sceneIllustrations, existingArray = null).first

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
                    put("server_chapter_count", detail.chapters.size)
                    put("chapters", chaptersJson)
                    put("companion_pdfs", pdfsJson)
                    put("scene_illustrations", scenesJson)
                }
                manifestMutex.withLock {
                    val manifestTmp = File(dir, "manifest.json.tmp")
                    manifestTmp.writeText(manifestObj.toString(2), Charsets.UTF_8)
                    manifestTmp.renameTo(File(dir, "manifest.json"))
                }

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

    /**
     * Auto-pulls and caches `remoteScenes` into an already-downloaded audiobook's local directory
     * (`scenes/scene_XX.jpg` + `manifest.json`) so newly generated AI illustrations appear immediately
     * and stay cached for offline playback without re-downloading the audio files.
     */
    suspend fun syncSceneIllustrationsForDownload(
        bookId: String,
        remoteScenes: List<SceneIllustration>,
        allowEmptyClear: Boolean = false,
    ): List<SceneIllustration> = withContext(Dispatchers.IO) {
        if ((remoteScenes.isEmpty() && !allowEmptyClear) || !isDownloaded(bookId)) return@withContext remoteScenes
        val dir = bookDir(bookId)
        val manifestFile = File(dir, "manifest.json")
        if (!manifestFile.exists()) return@withContext remoteScenes

        val existingArr = runCatching {
            JSONObject(manifestFile.readText(Charsets.UTF_8)).optJSONArray("scene_illustrations")
        }.getOrNull()

        val (scenesJson, localScenes) = cacheScenesIntoDir(dir, remoteScenes, existingArr)
        manifestMutex.withLock {
            runCatching {
                if (manifestFile.exists()) {
                    val obj = JSONObject(manifestFile.readText(Charsets.UTF_8))
                    obj.put("scene_illustrations", scenesJson)
                    val tmp = File(dir, "manifest.json.tmp")
                    tmp.writeText(obj.toString(2), Charsets.UTF_8)
                    tmp.renameTo(manifestFile)
                }
            }
        }
        localScenes
    }

    private fun cacheScenesIntoDir(
        dir: File,
        scenes: List<SceneIllustration>,
        existingArray: JSONArray?,
    ): Pair<JSONArray, List<SceneIllustration>> {
        val scenesJson = JSONArray()
        val scenesDir = File(dir, "scenes")
        if (scenes.isEmpty()) {
            if (scenesDir.exists()) scenesDir.deleteRecursively()
            return scenesJson to emptyList()
        }
        scenesDir.mkdirs()

        val prevRemoteById = mutableMapOf<String, String>()
        if (existingArray != null) {
            for (i in 0 until existingArray.length()) {
                val eo = existingArray.optJSONObject(i) ?: continue
                val eid = eo.optString("id", "")
                val erem = eo.optString("remote_url", "")
                if (eid.isNotBlank() && erem.isNotBlank()) prevRemoteById[eid] = erem
            }
        }

        val keepFileNames = mutableSetOf<String>()
        val resolvedList = mutableListOf<SceneIllustration>()
        scenes.forEachIndexed { idx, sc ->
            val safeId = sc.id.ifBlank { String.format("scene_%02d", idx + 1) }
                .replace(Regex("[^a-zA-Z0-9._-]+"), "_")
            val verTag = sc.imageUrl.substringAfter("v=", "").takeWhile { it.isDigit() }
            val fileName = if (verTag.isNotBlank()) "${safeId}_v${verTag}.jpg" else "$safeId.jpg"
            val relPath = "scenes/$fileName"
            val dest = File(dir, relPath)
            val alreadyFresh = dest.exists() && dest.length() > 0L &&
                (sc.imageUrl.startsWith("file:") || prevRemoteById[sc.id] == sc.imageUrl)

            if (!alreadyFresh && (sc.imageUrl.startsWith("http://") || sc.imageUrl.startsWith("https://"))) {
                runCatching {
                    val tmp = File(scenesDir, "$fileName.part")
                    downloadFile(sc.imageUrl, tmp) {}
                    if (tmp.exists() && tmp.length() > 0L) {
                        if (dest.exists()) dest.delete()
                        tmp.renameTo(dest)
                    } else {
                        tmp.delete()
                    }
                }
            }

            if (dest.exists() && dest.length() > 0L) {
                keepFileNames.add(dest.name)
            }
            val finalUrl = if (dest.exists() && dest.length() > 0L) {
                Uri.fromFile(dest).toString()
            } else {
                sc.imageUrl
            }
            val remoteRef = if (sc.imageUrl.startsWith("http://") || sc.imageUrl.startsWith("https://")) {
                sc.imageUrl
            } else {
                prevRemoteById[sc.id] ?: ""
            }

            scenesJson.put(JSONObject().apply {
                put("id", sc.id)
                put("order", sc.order)
                put("caption", sc.caption)
                put("chapter_index", sc.chapterIndex)
                put("position_sec", sc.positionSec)
                put("total_elapsed_sec", sc.totalElapsedSec)
                put("book_pct", sc.bookPct)
                put("local_file", if (dest.exists() && dest.length() > 0L) relPath else "")
                put("remote_url", remoteRef)
            })
            resolvedList.add(sc.copy(imageUrl = finalUrl))
        }
        // Clean up any superseded old version files or deleted scenes
        if (keepFileNames.isNotEmpty()) {
            scenesDir.listFiles()?.forEach { f ->
                if (f.isFile && !f.name.endsWith(".part") && f.name !in keepFileNames) {
                    runCatching { f.delete() }
                }
            }
        }
        return scenesJson to resolvedList
    }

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
