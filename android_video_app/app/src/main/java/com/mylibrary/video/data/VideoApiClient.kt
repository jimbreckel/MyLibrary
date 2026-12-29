package com.mylibrary.video.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Credentials
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URI
import java.util.concurrent.TimeUnit

data class CoursesPageResponse(
    val items: List<VideoCourseSummary>,
    val shelves: VideoShelvesSummary,
    val activeServerBase: String,
)

class VideoApiClient(
    private val settingsStore: VideoSettingsStore,
) {
    val httpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .followRedirects(true)
        .build()

    @Volatile
    var lastWorkingServerBase: String? = null
        private set

    fun candidateServerUrls(): List<String> {
        val s = settingsStore.current
        val raw = buildList {
            lastWorkingServerBase?.takeIf { it.isNotBlank() }?.let { add(it) }
            s.myLibraryLanUrl.takeIf { it.isNotBlank() }?.let { add(it.trimEnd('/')) }
            s.myLibraryExternalUrl.takeIf { it.isNotBlank() }?.let { add(it.trimEnd('/')) }
        }
        return raw.distinct()
    }

    fun resolveAbsoluteUrl(relOrAbs: String, baseOverride: String? = null): String {
        val trimmed = relOrAbs.trim()
        if (trimmed.startsWith("http://", ignoreCase = true) || trimmed.startsWith("https://", ignoreCase = true)) {
            return trimmed
        }
        val base = (baseOverride ?: lastWorkingServerBase ?: settingsStore.current.myLibraryLanUrl).trimEnd('/')
        val origin = try {
            val u = URI(base)
            val portPart = if (u.port > 0) ":${u.port}" else ""
            "${u.scheme}://${u.host}$portPart"
        } catch (_: Throwable) {
            base.removeSuffix("/mylibrary")
        }
        return if (trimmed.startsWith("/")) "$origin$trimmed" else "$base/$trimmed"
    }

    suspend fun fetchCourses(
        query: String = "",
        sort: String = "recent",
        tag: String = "",
        onlyInProgress: Boolean = false,
        onlyCompleted: Boolean = false,
        onlyInteresting: Boolean = false,
        forceRefresh: Boolean = false,
    ): Result<CoursesPageResponse> = withContext(Dispatchers.IO) {
        var lastErr: Throwable? = null
        for (base in candidateServerUrls()) {
            try {
                val urlBuilder = "$base/api/video/".toHttpUrlOrNull()?.newBuilder()
                    ?: continue
                urlBuilder.addQueryParameter("list", "1")
                urlBuilder.addQueryParameter("per_page", "200")
                urlBuilder.addQueryParameter("include_shelves", "1")
                urlBuilder.addQueryParameter("sort", sort)
                if (query.isNotBlank()) urlBuilder.addQueryParameter("q", query.trim())
                if (tag.isNotBlank()) urlBuilder.addQueryParameter("tag", tag)
                if (onlyInProgress) urlBuilder.addQueryParameter("in_progress", "1")
                if (onlyCompleted) urlBuilder.addQueryParameter("completed", "1")
                if (onlyInteresting) urlBuilder.addQueryParameter("interesting", "1")
                if (forceRefresh) urlBuilder.addQueryParameter("refresh", "1")

                val req = Request.Builder().url(urlBuilder.build()).get().build()
                httpClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
                    val root = JSONObject(resp.body?.string().orEmpty())
                    if (!root.optBoolean("ok", false)) {
                        throw IOException(root.optString("error", "API returned ok=false"))
                    }
                    lastWorkingServerBase = base
                    val arr = root.optJSONArray("items") ?: JSONArray()
                    val list = buildList {
                        for (i in 0 until arr.length()) {
                            val o = arr.optJSONObject(i) ?: continue
                            add(parseCourseSummary(o, base))
                        }
                    }
                    val shelves = parseShelves(root.optJSONObject("shelves"))
                    return@withContext Result.success(CoursesPageResponse(list, shelves, base))
                }
            } catch (e: Throwable) {
                lastErr = e
            }
        }
        Result.failure(lastErr ?: IOException("Unable to reach MyLibrary server"))
    }

    suspend fun fetchCourseDetail(itemId: String): Result<VideoCourseDetail> = withContext(Dispatchers.IO) {
        var lastErr: Throwable? = null
        for (base in candidateServerUrls()) {
            try {
                val url = "$base/api/video/".toHttpUrlOrNull()?.newBuilder()
                    ?.addQueryParameter("item_id", itemId)
                    ?.build() ?: continue
                val req = Request.Builder().url(url).get().build()
                httpClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
                    val root = JSONObject(resp.body?.string().orEmpty())
                    if (!root.optBoolean("ok", false)) {
                        throw IOException(root.optString("error", "Course not found"))
                    }
                    lastWorkingServerBase = base
                    return@withContext Result.success(parseCourseDetail(root, base))
                }
            } catch (e: Throwable) {
                lastErr = e
            }
        }
        Result.failure(lastErr ?: IOException("Unable to load course detail"))
    }

    suspend fun postVideoAction(payload: JSONObject): Result<JSONObject> = withContext(Dispatchers.IO) {
        val bodyBytes = payload.toString().toRequestBody("application/json; charset=utf-8".toMediaType())
        var lastErr: Throwable? = null
        for (base in candidateServerUrls()) {
            try {
                val req = Request.Builder()
                    .url("$base/api/video/")
                    .post(bodyBytes)
                    .build()
                httpClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
                    val obj = JSONObject(resp.body?.string().orEmpty())
                    lastWorkingServerBase = base
                    return@withContext Result.success(obj)
                }
            } catch (e: Throwable) {
                lastErr = e
            }
        }
        Result.failure(lastErr ?: IOException("Server unreachable"))
    }

    suspend fun fetchRemoteBookmarkJson(webdavKey: String): JSONObject? = withContext(Dispatchers.IO) {
        if (webdavKey.isBlank()) return@withContext null
        // 1. Try MyLibrary HTTP mirror endpoint first (zero WebDAV credentials required on LAN)
        for (base in candidateServerUrls()) {
            try {
                val url = "$base/api/video/".toHttpUrlOrNull()?.newBuilder()
                    ?.addQueryParameter("webdav_bookmarks", "1")
                    ?.addQueryParameter("video_key", webdavKey)
                    ?.build() ?: continue
                val req = Request.Builder().url(url).get().build()
                httpClient.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val root = JSONObject(resp.body?.string().orEmpty())
                        lastWorkingServerBase = base
                        val bm = root.optJSONObject("bookmark")
                        if (bm != null) return@withContext bm
                    }
                }
            } catch (_: Throwable) {
            }
        }

        // 2. Fallback: Direct Synology WebDAV (`Apps/Videos/<webdavKey>.json`) when off-LAN
        val s = settingsStore.current
        if (!s.webDavEnabled) return@withContext null
        val auth = if (s.webDavUsername.isNotBlank() || s.webDavPassword.isNotBlank()) {
            Credentials.basic(s.webDavUsername, s.webDavPassword)
        } else null
        val sub = s.webDavSubpath.trim('/')
        val bases = listOfNotNull(
            s.webDavLanUrl.takeIf { it.isNotBlank() },
            s.webDavExternalUrl.takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()

        for (davBase in bases) {
            try {
                val folder = if (sub.isEmpty()) "$davBase/" else "$davBase/$sub/"
                val req = Request.Builder()
                    .url("$folder$webdavKey.json")
                    .get()
                    .apply { if (auth != null) header("Authorization", auth) }
                    .build()
                httpClient.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        return@withContext JSONObject(resp.body?.string().orEmpty())
                    }
                }
            } catch (_: Throwable) {
            }
        }
        null
    }

    suspend fun pushRemoteBookmarkJson(webdavKey: String, stateJson: JSONObject): Boolean = withContext(Dispatchers.IO) {
        if (webdavKey.isBlank()) return@withContext false
        // 1. Push via MyLibrary HTTP `/api/video/` (`put_webdav_bookmark` + `save_position` mirror)
        val mirrorPayload = JSONObject().apply {
            put("action", "put_webdav_bookmark")
            put("video_key", webdavKey)
            put("bookmark", stateJson)
        }
        val httpRes = postVideoAction(mirrorPayload)
        if (httpRes.isSuccess) {
            // Also post save_position so server's primary index updates immediately
            val itemId = stateJson.optString("item_id", "")
            if (itemId.isNotBlank()) {
                runCatching {
                    postVideoAction(
                        JSONObject().apply {
                            put("action", "save_position")
                            put("item_id", itemId)
                            put("title", stateJson.optString("title", ""))
                            put("file_path", stateJson.optString("file_path", ""))
                            put("lesson_index", stateJson.optInt("lesson_index", 0))
                            put("lesson_title", stateJson.optString("lesson_title", ""))
                            put("section_title", stateJson.optString("section_title", ""))
                            put("position_sec", stateJson.optDouble("position_sec", 0.0))
                            put("lesson_duration_sec", stateJson.optDouble("lesson_duration_sec", 0.0))
                            put("lessons_count", stateJson.optInt("lessons_count", 1))
                            put("playback_rate", stateJson.optDouble("playback_rate", 1.0))
                        }
                    )
                }
            }
            return@withContext true
        }

        // 2. Fallback: Direct WebDAV PUT (`Apps/Videos/<webdavKey>.json`) when away from home LAN
        val s = settingsStore.current
        if (!s.webDavEnabled) return@withContext false
        val auth = if (s.webDavUsername.isNotBlank() || s.webDavPassword.isNotBlank()) {
            Credentials.basic(s.webDavUsername, s.webDavPassword)
        } else null
        val sub = s.webDavSubpath.trim('/')
        val bases = listOfNotNull(
            s.webDavLanUrl.takeIf { it.isNotBlank() },
            s.webDavExternalUrl.takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()
        val body = stateJson.toString(2).toRequestBody("application/json; charset=utf-8".toMediaType())

        for (davBase in bases) {
            try {
                val folder = if (sub.isEmpty()) "$davBase/" else "$davBase/$sub/"
                val req = Request.Builder()
                    .url("$folder$webdavKey.json")
                    .put(body)
                    .apply { if (auth != null) header("Authorization", auth) }
                    .build()
                httpClient.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful || resp.code == 201 || resp.code == 204) {
                        return@withContext true
                    }
                }
            } catch (_: Throwable) {
            }
        }
        false
    }

    private fun parseCourseSummary(o: JSONObject, base: String): VideoCourseSummary {
        val tagsArr = o.optJSONArray("tags") ?: JSONArray()
        val tags = buildList {
            for (i in 0 until tagsArr.length()) {
                val t = tagsArr.optString(i, "")
                if (t.isNotBlank()) add(t)
            }
        }
        return VideoCourseSummary(
            id = o.optString("id", ""),
            webdavKey = o.optString("webdav_key", ""),
            title = o.optString("title", "Untitled Course"),
            authors = o.optString("authors", "Unknown Author"),
            publisher = o.optString("publisher", ""),
            isbn = o.optString("isbn", ""),
            coverUrl = resolveAbsoluteUrl(o.optString("cover_url", ""), base),
            filePath = o.optString("file_path", ""),
            containerKind = o.optString("container_kind", "zip"),
            totalSize = o.optLong("total_size", 0L),
            totalDurationSec = o.optDouble("total_duration_sec", 0.0),
            formattedDuration = o.optString("formatted_duration", ""),
            sectionsCount = o.optInt("sections_count", 1),
            lessonsCount = o.optInt("lessons_count", 1),
            companionPdfsCount = o.optInt("companion_pdfs_count", 0),
            descriptionSnippet = o.optString("description_snippet", ""),
            isInteresting = o.optBoolean("is_interesting", false),
            tags = tags,
            progressPct = o.optDouble("progress_pct", 0.0),
            lessonIndex = o.optInt("lesson_index", 0),
            lessonTitle = o.optString("lesson_title", ""),
            positionSec = o.optDouble("position_sec", 0.0),
            completedLessonsCount = o.optInt("completed_lessons_count", 0),
            bookmarksCount = o.optInt("bookmarks_count", 0),
            updatedEpoch = o.optDouble("updated_epoch", 0.0),
        )
    }

    private fun parseShelves(o: JSONObject?): VideoShelvesSummary {
        if (o == null) return VideoShelvesSummary()
        val tagsArr = o.optJSONArray("tags") ?: JSONArray()
        val tags = buildList {
            for (i in 0 until tagsArr.length()) {
                val to = tagsArr.optJSONObject(i) ?: continue
                val name = to.optString("name", "")
                if (name.isNotBlank()) add(ShelfTagCount(name, to.optInt("count", 0)))
            }
        }
        return VideoShelvesSummary(
            totalCount = o.optInt("total_count", 0),
            inProgressCount = o.optInt("in_progress_count", 0),
            completedCount = o.optInt("completed_count", 0),
            interestingCount = o.optInt("interesting_count", 0),
            tags = tags,
        )
    }

    fun parseBookmarkStateJson(o: JSONObject?, fallbackId: String = "", fallbackWkey: String = ""): VideoBookmarkState {
        if (o == null) {
            return VideoBookmarkState(itemId = fallbackId, webdavKey = fallbackWkey)
        }
        val compArr = o.optJSONArray("completed_lessons") ?: JSONArray()
        val completed = buildList {
            for (i in 0 until compArr.length()) add(compArr.optInt(i, 0))
        }.distinct().sorted()

        val delArr = o.optJSONArray("deleted_pin_ids") ?: JSONArray()
        val deletedIds = buildList {
            for (i in 0 until delArr.length()) {
                val id = delArr.optString(i, "")
                if (id.isNotBlank()) add(id)
            }
        }

        val bmsArr = o.optJSONArray("bookmarks") ?: JSONArray()
        val pins = buildList {
            for (i in 0 until bmsArr.length()) {
                val bo = bmsArr.optJSONObject(i) ?: continue
                val pid = bo.optString("id", "")
                if (pid.isBlank() || pid in deletedIds) continue
                val pos = bo.optDouble("position_sec", 0.0)
                val lIdx = bo.optInt("lesson_index", 0)
                add(
                    VideoBookmarkPin(
                        id = pid,
                        lessonIndex = lIdx,
                        lessonNumber = bo.optInt("lesson_number", lIdx + 1),
                        lessonTitle = bo.optString("lesson_title", ""),
                        sectionTitle = bo.optString("section_title", ""),
                        positionSec = pos,
                        formattedPosition = bo.optString("formatted_position", formatHms(pos)),
                        label = bo.optString("label", "Bookmarked Moment"),
                        note = bo.optString("note", ""),
                        createdAt = bo.optString("created_at", ""),
                        createdEpoch = bo.optDouble("created_epoch", 0.0),
                    )
                )
            }
        }.sortedWith(compareBy<VideoBookmarkPin> { it.lessonIndex }.thenBy { it.positionSec })

        return VideoBookmarkState(
            itemId = o.optString("item_id", fallbackId).ifBlank { fallbackId },
            webdavKey = o.optString("webdav_key", fallbackWkey).ifBlank { fallbackWkey },
            title = o.optString("title", ""),
            filePath = o.optString("file_path", ""),
            lessonIndex = o.optInt("lesson_index", 0),
            lessonTitle = o.optString("lesson_title", ""),
            sectionTitle = o.optString("section_title", ""),
            positionSec = o.optDouble("position_sec", 0.0),
            lessonDurationSec = o.optDouble("lesson_duration_sec", 0.0),
            lessonsCount = o.optInt("lessons_count", 1).coerceAtLeast(1),
            completedLessons = completed,
            progressPct = o.optDouble("progress_pct", 0.0),
            playbackRate = o.optDouble("playback_rate", 1.0).toFloat().coerceIn(0.5f, 3.0f),
            bookmarks = pins,
            deletedPinIds = deletedIds,
            updatedEpoch = o.optDouble("updated_epoch", 0.0),
            dirtyForSync = o.optBoolean("dirty_for_sync", false),
        )
    }

    fun serializeBookmarkStateJson(state: VideoBookmarkState): JSONObject {
        return JSONObject().apply {
            put("item_id", state.itemId)
            put("webdav_key", state.webdavKey)
            put("title", state.title)
            put("file_path", state.filePath)
            put("lesson_index", state.lessonIndex)
            put("lesson_number", state.lessonIndex + 1)
            put("lesson_title", state.lessonTitle)
            put("section_title", state.sectionTitle)
            put("position_sec", state.positionSec)
            put("formatted_position", formatHms(state.positionSec))
            put("lesson_duration_sec", state.lessonDurationSec)
            put("lessons_count", state.lessonsCount)
            put("completed_lessons", JSONArray(state.completedLessons))
            put("progress_pct", state.progressPct)
            put("playback_rate", state.playbackRate.toDouble())
            put("deleted_pin_ids", JSONArray(state.deletedPinIds))
            put("updated_epoch", state.updatedEpoch)
            put("dirty_for_sync", state.dirtyForSync)
            put(
                "bookmarks",
                JSONArray().apply {
                    state.bookmarks.forEach { b ->
                        put(
                            JSONObject().apply {
                                put("id", b.id)
                                put("lesson_index", b.lessonIndex)
                                put("lesson_number", b.lessonNumber)
                                put("lesson_title", b.lessonTitle)
                                put("section_title", b.sectionTitle)
                                put("position_sec", b.positionSec)
                                put("formatted_position", b.formattedPosition.ifBlank { formatHms(b.positionSec) })
                                put("label", b.label)
                                put("note", b.note)
                                put("created_at", b.createdAt)
                                put("created_epoch", b.createdEpoch)
                            }
                        )
                    }
                }
            )
        }
    }

    private fun parseCourseDetail(root: JSONObject, base: String): VideoCourseDetail {
        val cid = root.optString("item_id", "")
        val wkey = root.optString("webdav_key", "")
        val bm = parseBookmarkStateJson(root.optJSONObject("bookmark_state"), cid, wkey)
        val completedSet = bm.completedLessons.toSet()

        val lessonsArr = root.optJSONArray("lessons") ?: JSONArray()
        val lessons = buildList {
            for (i in 0 until lessonsArr.length()) {
                val lo = lessonsArr.optJSONObject(i) ?: continue
                val idx = lo.optInt("index", i)
                add(
                    VideoLesson(
                        index = idx,
                        number = lo.optInt("number", idx + 1),
                        title = lo.optString("title", "Lesson ${idx + 1}"),
                        sectionIndex = lo.optInt("section_index", 1),
                        sectionTitle = lo.optString("section_title", "Course Lessons"),
                        summary = lo.optString("summary", ""),
                        fileName = lo.optString("file_name", "lesson_$idx.mp4"),
                        sizeBytes = lo.optLong("size_bytes", 0L),
                        durationSec = lo.optDouble("duration_sec", 0.0),
                        formattedDuration = lo.optString("formatted_duration", ""),
                        streamUrl = resolveAbsoluteUrl(lo.optString("stream_url", ""), base),
                        isCompleted = lo.optBoolean("is_completed", idx in completedSet) || idx in completedSet,
                    )
                )
            }
        }

        val pdfsArr = root.optJSONArray("companion_pdfs") ?: JSONArray()
        val pdfs = buildList {
            for (i in 0 until pdfsArr.length()) {
                val po = pdfsArr.optJSONObject(i) ?: continue
                add(
                    CompanionPdf(
                        index = i,
                        fileName = po.optString("file_name", "Document_${i + 1}.pdf"),
                        size = po.optLong("size", 0L),
                        pdfUrl = resolveAbsoluteUrl(po.optString("pdf_url", ""), base),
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

        return VideoCourseDetail(
            itemId = cid,
            webdavKey = wkey,
            title = root.optString("title", "Untitled Course"),
            authors = root.optString("authors", "Unknown Author"),
            publisher = root.optString("publisher", ""),
            isbn = root.optString("isbn", ""),
            coverUrl = resolveAbsoluteUrl(root.optString("cover_url", ""), base),
            filePath = root.optString("file_path", ""),
            containerKind = root.optString("container_kind", "zip"),
            isInteresting = root.optBoolean("is_interesting", false),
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
    }
}
