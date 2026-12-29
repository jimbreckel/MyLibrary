package com.mylibrary.video.data

import android.content.Context
import android.os.Environment
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap

/**
 * Manages offline course & individual lesson video downloads under
 * `getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)/courses/<course_id>/`.
 * Uses atomic `.part` -> `.mp4` renames and persists `course_manifest.json` so downloaded
 * courses browse and play 100% offline even when disconnected from home Wi-Fi.
 */
class VideoDownloader(
    private val context: Context,
    private val apiClient: VideoApiClient,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val activeJobs = ConcurrentHashMap<String, Job>()

    private val _activeDownloads = MutableStateFlow<Map<String, CourseDownloadProgress>>(emptyMap())
    val activeDownloads: StateFlow<Map<String, CourseDownloadProgress>> = _activeDownloads.asStateFlow()

    private val _downloadVersion = MutableStateFlow(0L)
    val downloadVersion: StateFlow<Long> = _downloadVersion.asStateFlow()

    private fun rootCoursesDir(): File {
        val base = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: File(context.filesDir, "Downloads")
        return File(base, "courses").apply { mkdirs() }
    }

    private fun safeId(id: String): String =
        id.replace(Regex("[^a-zA-Z0-9._-]+"), "_").trim('_').ifBlank { "course" }

    fun courseDir(courseId: String): File = File(rootCoursesDir(), safeId(courseId))

    fun lessonFile(courseId: String, lessonIndex: Int, fileName: String = ""): File {
        val ext = fileName.substringAfterLast('.', "mp4").lowercase().takeIf { it in listOf("mp4", "m4v", "mkv", "webm", "mov") } ?: "mp4"
        return File(courseDir(courseId), "lesson_%04d.%s".format(lessonIndex, ext))
    }

    fun pdfFile(courseId: String, pdfIndex: Int, fileName: String): File {
        val cleanName = fileName.replace(Regex("[^a-zA-Z0-9._ -]+"), "_").take(80).ifBlank { "doc_$pdfIndex.pdf" }
        return File(courseDir(courseId), "pdf_%02d_%s".format(pdfIndex, cleanName))
    }

    fun getOfflineLessonPath(courseId: String, lessonIndex: Int, fileName: String = ""): String? {
        val f = lessonFile(courseId, lessonIndex, fileName)
        return if (f.exists() && f.length() > 0L) f.absolutePath else null
    }

    fun countOfflineLessons(courseId: String): Int {
        val dir = courseDir(courseId)
        if (!dir.exists()) return 0
        return dir.listFiles()?.count {
            it.isFile && it.name.startsWith("lesson_") && !it.name.endsWith(".part") && it.length() > 0L
        } ?: 0
    }

    fun offlineBytesForCourse(courseId: String): Long {
        val dir = courseDir(courseId)
        if (!dir.exists()) return 0L
        return dir.listFiles()?.filter { it.isFile && !it.name.endsWith(".part") }?.sumOf { it.length() } ?: 0L
    }

    fun attachOfflinePaths(detail: VideoCourseDetail): VideoCourseDetail {
        val dir = courseDir(detail.itemId)
        if (!dir.exists()) return detail
        val updatedLessons = detail.lessons.map { l ->
            val local = getOfflineLessonPath(detail.itemId, l.index, l.fileName)
            l.copy(localFilePath = local)
        }
        val updatedPdfs = detail.companionPdfs.map { p ->
            val pf = pdfFile(detail.itemId, p.index, p.fileName)
            p.copy(localFilePath = if (pf.exists() && pf.length() > 0L) pf.absolutePath else null)
        }
        return detail.copy(lessons = updatedLessons, companionPdfs = updatedPdfs)
    }

    fun saveOfflineManifest(detail: VideoCourseDetail) {
        val dir = courseDir(detail.itemId).apply { mkdirs() }
        val obj = JSONObject().apply {
            put("item_id", detail.itemId)
            put("webdav_key", detail.webdavKey)
            put("title", detail.title)
            put("authors", detail.authors)
            put("publisher", detail.publisher)
            put("isbn", detail.isbn)
            put("cover_url", detail.coverUrl)
            put("file_path", detail.filePath)
            put("container_kind", detail.containerKind)
            put("description", detail.description)
            put("total_size", detail.totalSize)
            put("total_duration_sec", detail.totalDurationSec)
            put("formatted_duration", detail.formattedDuration)
            put("sections_count", detail.sectionsCount)
            put("lessons_count", detail.lessonsCount)
            put("tags", JSONArray(detail.tags))
            put(
                "lessons",
                JSONArray().apply {
                    detail.lessons.forEach { l ->
                        put(
                            JSONObject().apply {
                                put("index", l.index)
                                put("number", l.number)
                                put("title", l.title)
                                put("section_index", l.sectionIndex)
                                put("section_title", l.sectionTitle)
                                put("summary", l.summary)
                                put("file_name", l.fileName)
                                put("size_bytes", l.sizeBytes)
                                put("duration_sec", l.durationSec)
                                put("formatted_duration", l.formattedDuration)
                                put("stream_url", l.streamUrl)
                            }
                        )
                    }
                }
            )
            put(
                "companion_pdfs",
                JSONArray().apply {
                    detail.companionPdfs.forEach { p ->
                        put(
                            JSONObject().apply {
                                put("index", p.index)
                                put("file_name", p.fileName)
                                put("size", p.size)
                                put("pdf_url", p.pdfUrl)
                            }
                        )
                    }
                }
            )
        }
        val mf = File(dir, "course_manifest.json")
        val tmp = File(dir, ".course_manifest.json.tmp")
        tmp.writeText(obj.toString(2))
        if (mf.exists()) mf.delete()
        if (!tmp.renameTo(mf)) {
            tmp.copyTo(mf, overwrite = true)
            tmp.delete()
        }
    }

    fun loadOfflineCourseDetail(courseId: String, bookmarkRepo: VideoBookmarkRepository): VideoCourseDetail? {
        val dir = courseDir(courseId)
        val mf = File(dir, "course_manifest.json")
        if (!mf.exists()) return null
        return runCatching {
            val root = JSONObject(mf.readText())
            val cid = root.optString("item_id", courseId)
            val wkey = root.optString("webdav_key", "")
            val bm = bookmarkRepo.readLocal(cid, wkey) ?: VideoBookmarkState(itemId = cid, webdavKey = wkey)
            val compSet = bm.completedLessons.toSet()

            val lessonsArr = root.optJSONArray("lessons") ?: JSONArray()
            val lessons = buildList {
                for (i in 0 until lessonsArr.length()) {
                    val lo = lessonsArr.optJSONObject(i) ?: continue
                    val idx = lo.optInt("index", i)
                    val fn = lo.optString("file_name", "lesson_$idx.mp4")
                    add(
                        VideoLesson(
                            index = idx,
                            number = lo.optInt("number", idx + 1),
                            title = lo.optString("title", "Lesson ${idx + 1}"),
                            sectionIndex = lo.optInt("section_index", 1),
                            sectionTitle = lo.optString("section_title", "Course Lessons"),
                            summary = lo.optString("summary", ""),
                            fileName = fn,
                            sizeBytes = lo.optLong("size_bytes", 0L),
                            durationSec = lo.optDouble("duration_sec", 0.0),
                            formattedDuration = lo.optString("formatted_duration", ""),
                            streamUrl = lo.optString("stream_url", ""),
                            localFilePath = getOfflineLessonPath(cid, idx, fn),
                            isCompleted = idx in compSet,
                        )
                    )
                }
            }
            val pdfsArr = root.optJSONArray("companion_pdfs") ?: JSONArray()
            val pdfs = buildList {
                for (i in 0 until pdfsArr.length()) {
                    val po = pdfsArr.optJSONObject(i) ?: continue
                    val fn = po.optString("file_name", "doc_$i.pdf")
                    val pf = pdfFile(cid, i, fn)
                    add(
                        CompanionPdf(
                            index = i,
                            fileName = fn,
                            size = po.optLong("size", 0L),
                            pdfUrl = po.optString("pdf_url", ""),
                            localFilePath = if (pf.exists() && pf.length() > 0L) pf.absolutePath else null,
                        )
                    )
                }
            }
            val tagsArr = root.optJSONArray("tags") ?: JSONArray()
            val tags = buildList {
                for (i in 0 until tagsArr.length()) {
                    val t = tagsArr.optString(i, "")
                    if (t.isNotBlank()) add(t)
                }
            }
            VideoCourseDetail(
                itemId = cid,
                webdavKey = wkey,
                title = root.optString("title", "Offline Course"),
                authors = root.optString("authors", "Unknown Author"),
                publisher = root.optString("publisher", ""),
                isbn = root.optString("isbn", ""),
                coverUrl = root.optString("cover_url", ""),
                filePath = root.optString("file_path", ""),
                containerKind = root.optString("container_kind", "zip"),
                isInteresting = false,
                tags = tags,
                description = root.optString("description", ""),
                totalSize = root.optLong("total_size", 0L),
                totalDurationSec = root.optDouble("total_duration_sec", 0.0),
                formattedDuration = root.optString("formatted_duration", ""),
                sectionsCount = root.optInt("sections_count", 1),
                lessonsCount = lessons.size.coerceAtLeast(1),
                lessons = lessons,
                companionPdfs = pdfs,
                bookmarkState = bm,
            )
        }.getOrNull()
    }

    fun listAllOfflineCourseSummaries(bookmarkRepo: VideoBookmarkRepository): List<VideoCourseSummary> {
        val root = rootCoursesDir()
        val dirs = root.listFiles()?.filter { it.isDirectory } ?: return emptyList()
        return dirs.mapNotNull { d ->
            val mf = File(d, "course_manifest.json")
            if (!mf.exists()) return@mapNotNull null
            val detail = loadOfflineCourseDetail(d.name, bookmarkRepo) ?: return@mapNotNull null
            val offlineCnt = countOfflineLessons(detail.itemId)
            if (offlineCnt <= 0) return@mapNotNull null
            val bm = detail.bookmarkState
            VideoCourseSummary(
                id = detail.itemId,
                webdavKey = detail.webdavKey,
                title = detail.title,
                authors = detail.authors,
                publisher = detail.publisher,
                isbn = detail.isbn,
                coverUrl = detail.coverUrl,
                filePath = detail.filePath,
                containerKind = detail.containerKind,
                totalSize = offlineBytesForCourse(detail.itemId),
                totalDurationSec = detail.totalDurationSec,
                formattedDuration = detail.formattedDuration,
                sectionsCount = detail.sectionsCount,
                lessonsCount = detail.lessonsCount,
                companionPdfsCount = detail.companionPdfs.size,
                descriptionSnippet = detail.description.take(240),
                tags = detail.tags,
                progressPct = bm.progressPct,
                lessonIndex = bm.lessonIndex,
                lessonTitle = bm.lessonTitle,
                positionSec = bm.positionSec,
                completedLessonsCount = bm.completedLessons.size,
                bookmarksCount = bm.bookmarks.size,
                updatedEpoch = bm.updatedEpoch,
                offlineLessonsCount = offlineCnt,
            )
        }.sortedByDescending { it.updatedEpoch }
    }

    fun enqueueCourseDownload(detail: VideoCourseDetail, onlyLessonIndex: Int? = null) {
        val cid = detail.itemId
        if (activeJobs[cid]?.isActive == true) return
        saveOfflineManifest(detail)

        val targets = if (onlyLessonIndex != null) {
            detail.lessons.filter { it.index == onlyLessonIndex }
        } else {
            detail.lessons
        }
        if (targets.isEmpty()) return

        val job = scope.launch {
            try {
                val dir = courseDir(cid).apply { mkdirs() }
                targets.forEachIndexed { pos, lesson ->
                    if (!isActive) return@launch
                    val dest = lessonFile(cid, lesson.index, lesson.fileName)
                    if (dest.exists() && dest.length() > 0L && (lesson.sizeBytes <= 0L || dest.length() == lesson.sizeBytes)) {
                        return@forEachIndexed
                    }
                    updateProgress(
                        CourseDownloadProgress(
                            courseId = cid,
                            courseTitle = detail.title,
                            currentLessonNumber = pos + 1,
                            totalLessons = targets.size,
                            statusText = "Lesson ${lesson.number}: ${lesson.title}",
                        )
                    )
                    downloadUrlToFile(
                        url = apiClient.resolveAbsoluteUrl(lesson.streamUrl),
                        dest = dest,
                        dir = dir,
                    ) { dl, tot ->
                        updateProgress(
                            CourseDownloadProgress(
                                courseId = cid,
                                courseTitle = detail.title,
                                currentLessonNumber = pos + 1,
                                totalLessons = targets.size,
                                bytesDownloaded = dl,
                                totalBytes = tot.takeIf { it > 0L } ?: lesson.sizeBytes,
                                statusText = "Lesson ${lesson.number} (${pos + 1}/${targets.size})",
                            )
                        )
                    }
                    bumpVersion()
                }

                // When downloading full course, also fetch companion PDFs
                if (onlyLessonIndex == null) {
                    detail.companionPdfs.forEach { pdf ->
                        if (!isActive) return@launch
                        val pf = pdfFile(cid, pdf.index, pdf.fileName)
                        if (!pf.exists() || pf.length() == 0L) {
                            runCatching {
                                downloadUrlToFile(apiClient.resolveAbsoluteUrl(pdf.pdfUrl), pf, dir) { _, _ -> }
                            }
                        }
                    }
                }
            } catch (_: CancellationException) {
            } catch (_: Throwable) {
            } finally {
                activeJobs.remove(cid)
                _activeDownloads.value = _activeDownloads.value - cid
                bumpVersion()
            }
        }
        activeJobs[cid] = job
    }

    suspend fun downloadCompanionPdfNow(courseId: String, pdf: CompanionPdf): Result<File> = withContext(Dispatchers.IO) {
        try {
            val dir = courseDir(courseId).apply { mkdirs() }
            val dest = pdfFile(courseId, pdf.index, pdf.fileName)
            if (dest.exists() && dest.length() > 0L) return@withContext Result.success(dest)
            downloadUrlToFile(apiClient.resolveAbsoluteUrl(pdf.pdfUrl), dest, dir) { _, _ -> }
            bumpVersion()
            Result.success(dest)
        } catch (e: Throwable) {
            Result.failure(e)
        }
    }

    fun cancelDownload(courseId: String) {
        activeJobs.remove(courseId)?.cancel()
        _activeDownloads.value = _activeDownloads.value - courseId
    }

    fun deleteSingleOfflineLesson(courseId: String, lessonIndex: Int, fileName: String = "") {
        runCatching {
            val f = lessonFile(courseId, lessonIndex, fileName)
            if (f.exists()) f.delete()
            bumpVersion()
        }
    }

    fun deleteOfflineCourse(courseId: String) {
        cancelDownload(courseId)
        runCatching {
            courseDir(courseId).deleteRecursively()
            bumpVersion()
        }
    }

    private fun downloadUrlToFile(
        url: String,
        dest: File,
        dir: File,
        onProgress: (Long, Long) -> Unit,
    ) {
        val part = File(dir, ".${dest.name}.part")
        val req = Request.Builder().url(url).get().build()
        apiClient.httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("Download HTTP ${resp.code}")
            val body = resp.body ?: throw IOException("Empty response body")
            val total = body.contentLength()
            var downloaded = 0L
            body.byteStream().use { input ->
                FileOutputStream(part).use { out ->
                    val buf = ByteArray(65536)
                    var read: Int
                    while (input.read(buf).also { read = it } != -1) {
                        out.write(buf, 0, read)
                        downloaded += read
                        onProgress(downloaded, total)
                    }
                }
            }
        }
        if (dest.exists()) dest.delete()
        if (!part.renameTo(dest)) {
            part.copyTo(dest, overwrite = true)
            part.delete()
        }
    }

    private fun updateProgress(p: CourseDownloadProgress) {
        _activeDownloads.value = _activeDownloads.value + (p.courseId to p)
    }

    private fun bumpVersion() {
        _downloadVersion.value = System.currentTimeMillis()
    }
}
