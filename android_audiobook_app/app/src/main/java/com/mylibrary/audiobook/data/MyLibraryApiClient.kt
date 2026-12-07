package com.mylibrary.audiobook.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class MyLibraryApiClient(
    private val settingsStore: SettingsStore
) {
    val httpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    @Volatile
    private var activeServerUrl: String? = null

    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private fun candidateServerUrls(): List<String> {
        val s = settingsStore.current
        return listOfNotNull(
            activeServerUrl,
            s.myLibraryLanUrl.takeIf { it.isNotBlank() },
            s.myLibraryExternalUrl.takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()
    }

    fun resolveAbsoluteUrl(relativeOrAbsolute: String, baseOverride: String? = null): String {
        if (relativeOrAbsolute.startsWith("http://") || relativeOrAbsolute.startsWith("https://")) {
            return relativeOrAbsolute
        }
        val base = (baseOverride ?: activeServerUrl ?: settingsStore.current.myLibraryLanUrl).trimEnd('/')
        val origin = Regex("^(https?://[^/]+)").find(base)?.groupValues?.get(1) ?: base
        return if (relativeOrAbsolute.startsWith("/")) "$origin$relativeOrAbsolute" else "$base/$relativeOrAbsolute"
    }

    private suspend fun <T> withServerFailover(block: (serverBase: String) -> T): Result<T> =
        withContext(Dispatchers.IO) {
            val urls = candidateServerUrls()
            if (urls.isEmpty()) return@withContext Result.failure(IOException("No MyLibrary server URL configured"))
            var lastErr: Throwable = IOException("MyLibrary server unreachable")
            for (u in urls) {
                try {
                    val res = block(u)
                    activeServerUrl = u
                    return@withContext Result.success(res)
                } catch (e: Throwable) {
                    lastErr = e
                }
            }
            Result.failure(lastErr)
        }

    suspend fun fetchAudiobookList(
        query: String = "",
        sort: String = "recent",
        page: Int = 1,
        perPage: Int = 120,
    ): Result<Pair<List<Audiobook>, Int>> = withServerFailover { base ->
        val qEnc = URLEncoder.encode(query, "UTF-8")
        val url = "$base/api/audiobook/?list=1&q=$qEnc&sort=$sort&page=$page&per_page=$perPage"
        val req = Request.Builder().url(url).get().build()
        httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("MyLibrary HTTP ${resp.code}")
            val json = JSONObject(resp.body?.string().orEmpty())
            if (!json.optBoolean("ok", false)) {
                throw IOException(json.optString("error", "API error"))
            }
            val arr = json.optJSONArray("items") ?: JSONArray()
            val list = buildList {
                for (i in 0 until arr.length()) {
                    val it = arr.getJSONObject(i)
                    val id = it.optString("item_id")
                    val title = it.optString("title", "Audiobook")
                    val dirPath = it.optString("dir_path", "")
                    val wkey = it.optString("webdav_key", "").ifBlank {
                        computeWebDavBookKey(title = title, filePath = dirPath, itemId = id)
                    }
                    val bmObj = it.optJSONObject("bookmark_state")
                    val bm = if (bmObj != null && bmObj.length() > 0) {
                        BookmarkState.fromJson(bmObj, fallbackKey = wkey).copy(
                            bookKey = wkey,
                            catalogItemId = id,
                            title = title,
                            authors = it.optString("authors", ""),
                            filePath = dirPath,
                        )
                    } else null
                    add(
                        Audiobook(
                            id = id,
                            webdavKey = wkey,
                            title = title,
                            authors = it.optString("authors", ""),
                            publisher = it.optString("publisher", ""),
                            asin = it.optString("asin", ""),
                            coverUrl = it.optString("cover_url", "").takeIf { c -> c.isNotBlank() }
                                ?.let { c -> resolveAbsoluteUrl(c, base) },
                            dirPath = dirPath,
                            source = AudiobookSource.MYLIBRARY_STREAM,
                            totalDurationSec = bm?.totalDurationSec ?: 0.0,
                            bookmarkState = bm,
                        )
                    )
                }
            }
            list to json.optInt("total", list.size)
        }
    }

    suspend fun fetchAudiobookDetail(itemId: String): Result<Audiobook> = withServerFailover { base ->
        val idEnc = URLEncoder.encode(itemId, "UTF-8")
        val url = "$base/api/audiobook/?item_id=$idEnc"
        val req = Request.Builder().url(url).get().build()
        httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("MyLibrary detail HTTP ${resp.code}")
            val json = JSONObject(resp.body?.string().orEmpty())
            if (!json.optBoolean("ok", false)) {
                throw IOException(json.optString("error", "Audiobook not found"))
            }
            val id = json.optString("item_id", itemId)
            val title = json.optString("title", "Audiobook")
            val dirPath = json.optString("dir_path", "")
            val wkey = json.optString("webdav_key", "").ifBlank {
                computeWebDavBookKey(title = title, filePath = dirPath, itemId = id)
            }
            val chArr = json.optJSONArray("chapters") ?: JSONArray()
            val chapters = buildList {
                for (i in 0 until chArr.length()) {
                    val c = chArr.getJSONObject(i)
                    val streamRel = c.optString("stream_url", "/mylibrary/api/audiobook/stream/?item_id=$id&chapter=$i")
                    add(
                        AudiobookChapter(
                            index = c.optInt("index", i),
                            title = c.optString("title", "Chapter ${i + 1}"),
                            fileName = c.optString("file_name", "chapter_$i.m4b"),
                            uri = resolveAbsoluteUrl(streamRel, base),
                            durationSec = c.optDouble("duration_sec", 0.0),
                            sizeBytes = c.optLong("size", 0L),
                            startMs = c.optLong("start_ms", 0L),
                            endMs = c.optLong("end_ms", -1L),
                        )
                    )
                }
            }
            val pdfArr = json.optJSONArray("companion_pdfs") ?: JSONArray()
            val pdfs = buildList {
                for (i in 0 until pdfArr.length()) {
                    val p = pdfArr.getJSONObject(i)
                    val rel = p.optString("pdf_url", "")
                    if (rel.isNotBlank()) {
                        add(CompanionPdf(p.optString("file_name", "Companion.pdf"), resolveAbsoluteUrl(rel, base)))
                    }
                }
            }
            val bmObj = json.optJSONObject("bookmark_state")
            val bm = if (bmObj != null && bmObj.length() > 0) {
                BookmarkState.fromJson(bmObj, fallbackKey = wkey).copy(
                    bookKey = wkey,
                    catalogItemId = id,
                    title = title,
                    authors = json.optString("authors", ""),
                    filePath = dirPath,
                )
            } else null

            Audiobook(
                id = id,
                webdavKey = wkey,
                title = title,
                authors = json.optString("authors", ""),
                publisher = json.optString("publisher", ""),
                asin = json.optString("asin", ""),
                coverUrl = json.optString("cover_url", "").takeIf { it.isNotBlank() }
                    ?.let { resolveAbsoluteUrl(it, base) },
                dirPath = dirPath,
                source = AudiobookSource.MYLIBRARY_STREAM,
                totalDurationSec = json.optDouble("total_duration_sec", chapters.sumOf { it.durationSec }),
                totalSizeBytes = json.optLong("total_size", 0L),
                chapters = chapters,
                companionPdfs = pdfs,
                bookmarkState = bm,
            )
        }
    }

    suspend fun postPositionToServer(state: BookmarkState, bookmarkLabel: String = ""): Result<Unit> {
        if (state.catalogItemId.isBlank()) return Result.success(Unit)
        return withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", if (bookmarkLabel.isNotBlank()) "add_bookmark" else "save_position")
                put("item_id", state.catalogItemId)
                put("chapter_index", state.chapterIndex)
                put("chapter_title", state.chapterTitle)
                put("position_sec", state.positionSec)
                put("total_elapsed_sec", state.totalElapsedSec)
                put("total_duration_sec", state.totalDurationSec)
                put("playback_rate", state.playbackRate.toDouble())
                put("sleep_timer_minutes", state.sleepTimerMinutes)
                put("file_path", state.filePath)
                put("label", bookmarkLabel)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/audiobook/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("MyLibrary POST HTTP ${resp.code}")
            }
        }
    }

    suspend fun deleteBookmarkOnServer(itemId: String, bookmarkId: String): Result<Unit> {
        if (itemId.isBlank()) return Result.success(Unit)
        return withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "delete_bookmark")
                put("item_id", itemId)
                put("bookmark_id", bookmarkId)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/audiobook/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("MyLibrary DELETE BM HTTP ${resp.code}")
            }
        }
    }
}
