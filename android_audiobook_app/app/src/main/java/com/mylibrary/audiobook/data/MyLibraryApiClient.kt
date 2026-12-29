package com.mylibrary.audiobook.data

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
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
    private val settingsStore: SettingsStore,
    private val context: Context? = null,
) {
    val httpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(45, TimeUnit.SECONDS)
        .writeTimeout(25, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .followRedirects(true)
        .build()

    private val lanQuickClient: OkHttpClient = httpClient.newBuilder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .writeTimeout(12, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var activeServerUrl: String? = null

    @Volatile
    private var offlineCooldownUntilMs: Long = 0L

    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private fun isPrivateLanUrl(url: String): Boolean {
        val lower = url.trim().lowercase()
        val host = Regex("^https?://([^/:?#]+)").find(lower)?.groupValues?.get(1) ?: return false
        if (host == "localhost" || host == "127.0.0.1" || host.endsWith(".local")) return true
        if (host.startsWith("192.168.") || host.startsWith("10.")) return true
        val m172 = Regex("^172\\.(\\d{1,3})\\.").find(host)
        if (m172 != null) {
            val second = m172.groupValues[1].toIntOrNull() ?: return false
            if (second in 16..31) return true
        }
        return false
    }

    private fun hasLocalNetworkTransport(): Boolean {
        val ctx = context ?: return true
        return try {
            val cm = ctx.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return true
            val net = cm.activeNetwork ?: return false
            val caps = cm.getNetworkCapabilities(net) ?: return false
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
        } catch (_: Throwable) {
            true
        }
    }

    private fun hasAnyInternetTransport(): Boolean {
        val ctx = context ?: return true
        return try {
            val cm = ctx.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return true
            val net = cm.activeNetwork ?: return false
            val caps = cm.getNetworkCapabilities(net) ?: return false
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
        } catch (_: Throwable) {
            true
        }
    }

    fun resetOfflineCooldown() {
        offlineCooldownUntilMs = 0L
    }

    private fun clientForUrl(url: String): OkHttpClient =
        if (isPrivateLanUrl(url)) lanQuickClient else httpClient

    fun isLikelyOffline(): Boolean {
        if (!hasAnyInternetTransport()) return true
        if (System.currentTimeMillis() < offlineCooldownUntilMs) return true
        val s = settingsStore.current
        val configured = listOf(s.myLibraryLanUrl, s.myLibraryExternalUrl)
            .map { it.trim().trimEnd('/') }
            .filter { it.isNotBlank() }
        if (configured.isNotEmpty() && configured.all { isPrivateLanUrl(it) } && !hasLocalNetworkTransport()) {
            return true
        }
        return false
    }

    fun candidateServerUrls(): List<String> {
        val s = settingsStore.current
        val lan = s.myLibraryLanUrl.trim().trimEnd('/')
        val directGunicornFallback = if (lan.contains(":8080/")) {
            lan.replaceFirst(":8080/", ":8000/")
        } else if (lan.endsWith(":8080")) {
            lan.removeSuffix(":8080") + ":8000"
        } else null
        val all = listOfNotNull(
            activeServerUrl,
            lan.takeIf { it.isNotBlank() },
            directGunicornFallback,
            s.myLibraryExternalUrl.trim().trimEnd('/').takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()
        return if (!hasLocalNetworkTransport()) {
            all.filterNot { isPrivateLanUrl(it) }
        } else {
            all
        }
    }

    fun resolveAbsoluteUrl(relativeOrAbsolute: String, baseOverride: String? = null): String {
        if (relativeOrAbsolute.startsWith("http://") || relativeOrAbsolute.startsWith("https://")) {
            return relativeOrAbsolute
        }
        val base = (baseOverride ?: activeServerUrl ?: settingsStore.current.myLibraryLanUrl).trimEnd('/')
        val origin = Regex("^(https?://[^/]+)").find(base)?.groupValues?.get(1) ?: base
        return if (relativeOrAbsolute.startsWith("/")) "$origin$relativeOrAbsolute" else "$base/$relativeOrAbsolute"
    }

    private suspend fun <T> withServerFailover(
        respectOfflineCooldown: Boolean = false,
        block: (serverBase: String) -> T,
    ): Result<T> =
        withContext(Dispatchers.IO) {
            if (respectOfflineCooldown && isLikelyOffline()) {
                return@withContext Result.failure(IOException("Offline — server unreachable"))
            }
            val urls = candidateServerUrls()
            if (urls.isEmpty()) return@withContext Result.failure(IOException("Offline — no reachable MyLibrary server URL"))
            var lastErr: Throwable = IOException("MyLibrary server unreachable")
            for (u in urls) {
                try {
                    val res = block(u)
                    activeServerUrl = u
                    offlineCooldownUntilMs = 0L
                    return@withContext Result.success(res)
                } catch (e: Throwable) {
                    if (u == activeServerUrl) {
                        activeServerUrl = null
                    }
                    lastErr = IOException("${e.message ?: e.javaClass.simpleName} ($u)", e)
                }
            }
            offlineCooldownUntilMs = System.currentTimeMillis() + 25_000L
            Result.failure(lastErr)
        }

    data class AudiobookListPage(
        val items: List<Audiobook>,
        val total: Int,
        val hasMore: Boolean,
        val shelves: AudiobookShelvesSummary? = null,
    )

    private fun parseShelfCounts(arr: JSONArray?): List<ShelfCount> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val n = o.optString("name", "").trim()
                if (n.isNotBlank()) add(ShelfCount(n, o.optInt("count", 0)))
            }
        }
    }

    private fun parseShelvesSummary(obj: JSONObject?): AudiobookShelvesSummary? {
        if (obj == null) return null
        return AudiobookShelvesSummary(
            totalAudiobooks = obj.optInt("total_audiobooks", 0),
            interestingCount = obj.optInt("interesting_count", 0),
            new7dCount = obj.optInt("new_7d_count", 0),
            new30dCount = obj.optInt("new_30d_count", 0),
            tagShelves = parseShelfCounts(obj.optJSONArray("tag_shelves")),
            topAuthors = parseShelfCounts(obj.optJSONArray("top_authors")),
            topPublishers = parseShelfCounts(obj.optJSONArray("top_publishers")),
        )
    }

    private fun parseTagsList(arr: JSONArray?): List<String> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val v = arr.optString(i, "").trim()
                if (v.isNotBlank()) add(v)
            }
        }
    }

    suspend fun fetchShelvesSummary(forceRefresh: Boolean = false): Result<AudiobookShelvesSummary> =
        withServerFailover { base ->
            val ref = if (forceRefresh) "&refresh=1" else ""
            val req = Request.Builder().url("$base/api/audiobook/?shelves=1$ref").get().build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("MyLibrary shelves HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Shelves error"))
                }
                parseShelvesSummary(json) ?: AudiobookShelvesSummary()
            }
        }

    suspend fun fetchAudiobookCatalogPage(
        query: String = "",
        sort: String = "recent",
        page: Int = 1,
        perPage: Int = 60,
        onlyInteresting: Boolean = false,
        newDays: Int = 0,
        tagFilter: String = "",
        authorFilter: String = "",
        publisherFilter: String = "",
        includeShelves: Boolean = false,
    ): Result<AudiobookListPage> = withServerFailover { base ->
        val sb = StringBuilder("$base/api/audiobook/?list=1")
        if (query.isNotBlank()) sb.append("&q=").append(URLEncoder.encode(query, "UTF-8"))
        sb.append("&sort=").append(URLEncoder.encode(sort, "UTF-8"))
        sb.append("&page=").append(page)
        sb.append("&per_page=").append(perPage)
        if (onlyInteresting) sb.append("&interesting=1")
        if (newDays > 0) sb.append("&new_days=").append(newDays)
        if (tagFilter.isNotBlank()) sb.append("&tag=").append(URLEncoder.encode(tagFilter, "UTF-8"))
        if (authorFilter.isNotBlank()) sb.append("&author=").append(URLEncoder.encode(authorFilter, "UTF-8"))
        if (publisherFilter.isNotBlank()) sb.append("&publisher=").append(URLEncoder.encode(publisherFilter, "UTF-8"))
        if (includeShelves) sb.append("&include_shelves=1")

        val req = Request.Builder().url(sb.toString()).get().build()
        clientForUrl(base).newCall(req).execute().use { resp ->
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
                    val yearVal = if (it.has("pub_year") && !it.isNull("pub_year")) it.optInt("pub_year") else null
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
                            isInteresting = it.optBoolean("is_interesting", false),
                            tags = parseTagsList(it.optJSONArray("tags")),
                            descriptionSnippet = it.optString("description_snippet", ""),
                            pubYear = yearVal,
                            addedDate = it.optString("added_date", ""),
                        )
                    )
                }
            }
            AudiobookListPage(
                items = list,
                total = json.optInt("total", list.size),
                hasMore = json.optBoolean("has_more", false),
                shelves = parseShelvesSummary(json.optJSONObject("shelves")),
            )
        }
    }

    suspend fun fetchAudiobookList(
        query: String = "",
        sort: String = "recent",
        page: Int = 1,
        perPage: Int = 120,
    ): Result<Pair<List<Audiobook>, Int>> =
        fetchAudiobookCatalogPage(query = query, sort = sort, page = page, perPage = perPage)
            .map { it.items to it.total }

    suspend fun fetchAudiobookDetail(itemId: String): Result<Audiobook> = withServerFailover { base ->
        val idEnc = URLEncoder.encode(itemId, "UTF-8")
        val url = "$base/api/audiobook/?item_id=$idEnc"
        val req = Request.Builder().url(url).get().build()
        clientForUrl(base).newCall(req).execute().use { resp ->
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
                isInteresting = json.optBoolean("is_interesting", false),
                tags = parseTagsList(json.optJSONArray("tags")),
                descriptionSnippet = json.optString("description_snippet", ""),
                pubYear = if (json.has("pub_year") && !json.isNull("pub_year")) json.optInt("pub_year") else null,
                bookmarkSync = BookmarkSyncStatus.fromJson(json.optJSONObject("bookmark_sync")),
                sceneIllustrations = buildList {
                    val scArr = json.optJSONArray("scene_illustrations") ?: JSONArray()
                    for (i in 0 until scArr.length()) {
                        val s = scArr.optJSONObject(i) ?: continue
                        val rawUrl = s.optString("image_url", "")
                        if (rawUrl.isNotBlank()) {
                            add(
                                SceneIllustration(
                                    id = s.optString("id", "scene_${i + 1}"),
                                    order = s.optInt("order", i + 1),
                                    caption = s.optString("caption", ""),
                                    chapterIndex = s.optInt("chapter_index", 0),
                                    positionSec = s.optDouble("position_sec", 0.0),
                                    totalElapsedSec = s.optDouble("total_elapsed_sec", 0.0),
                                    bookPct = s.optDouble("book_pct", 0.0),
                                    imageUrl = resolveAbsoluteUrl(rawUrl, base),
                                )
                            )
                        }
                    }
                },
            )
        }
    }

    suspend fun regenerateSceneOnServer(
        itemId: String,
        sceneId: String,
        customPrompt: String = "",
    ): Result<Unit> = withServerFailover { base ->
        val body = JSONObject().apply {
            put("action", "regenerate_scene")
            put("item_id", itemId)
            put("scene_id", sceneId)
            put("custom_prompt", customPrompt.trim())
        }.toString().toRequestBody(jsonType)
        val longClient = httpClient.newBuilder()
            .callTimeout(75, java.util.concurrent.TimeUnit.SECONDS)
            .readTimeout(70, java.util.concurrent.TimeUnit.SECONDS)
            .build()
        val req = Request.Builder().url("$base/api/illustrations/").post(body).build()
        longClient.newCall(req).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            val json = runCatching { JSONObject(raw) }.getOrNull()
            if (!resp.isSuccessful || json?.optBoolean("ok", false) != true) {
                throw IOException(json?.optString("error")?.ifBlank { null } ?: "Regenerate HTTP ${resp.code}")
            }
        }
    }

    suspend fun deleteSceneOnServer(
        itemId: String,
        sceneId: String,
    ): Result<Unit> = withServerFailover { base ->
        val body = JSONObject().apply {
            put("action", "delete_scene")
            put("item_id", itemId)
            put("scene_id", sceneId)
        }.toString().toRequestBody(jsonType)
        val req = Request.Builder().url("$base/api/illustrations/").post(body).build()
        httpClient.newCall(req).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            val json = runCatching { JSONObject(raw) }.getOrNull()
            if (!resp.isSuccessful || json?.optBoolean("ok", false) != true) {
                throw IOException(json?.optString("error")?.ifBlank { null } ?: "Remove scene HTTP ${resp.code}")
            }
        }
    }

    suspend fun toggleInterestingOnServer(itemId: String, targetState: Boolean? = null): Result<Boolean> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "toggle_interesting")
                put("item_id", itemId)
                if (targetState != null) put("is_interesting", targetState)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/audiobook/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("MyLibrary interesting HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Toggle interesting failed"))
                }
                json.optBoolean("is_interesting", targetState ?: false)
            }
        }

    suspend fun modifyTagOnServer(itemId: String, tag: String, remove: Boolean = false): Result<List<String>> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", if (remove) "remove_tag" else "add_tag")
                put("item_id", itemId)
                put("tag", tag.trim())
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/audiobook/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("MyLibrary tag HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Update tag failed"))
                }
                parseTagsList(json.optJSONArray("tags"))
            }
        }

    suspend fun postPositionToServer(state: BookmarkState, bookmarkLabel: String = ""): Result<Unit> {
        if (state.catalogItemId.isBlank()) return Result.success(Unit)
        return withServerFailover(respectOfflineCooldown = true) { base ->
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
            clientForUrl(base).newCall(req).execute().use { resp ->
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

    /**
     * Fetch a single `/webdav/Apps/Audiobooks/<bookKey>.json` bookmark via the MyLibrary Server
     * WebDAV bridge (works on LAN/VPN without Synology WebDAV port 5005 or a separate password).
     */
    suspend fun fetchServerWebDavBookmark(bookKey: String): Result<BookmarkState?> =
        withServerFailover(respectOfflineCooldown = true) { base ->
            val keyEnc = URLEncoder.encode(bookKey, "UTF-8")
            val req = Request.Builder().url("$base/api/audiobook/?webdav_bookmarks=1&book_key=$keyEnc").get().build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Server WebDAV bookmark HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Server WebDAV bookmark error"))
                }
                val bmObj = json.optJSONObject("bookmark") ?: return@withServerFailover null
                BookmarkState.fromJson(bmObj, fallbackKey = bookKey)
            }
        }

    /**
     * Fetch all `/webdav/Apps/Audiobooks/<bookKey>.json` bookmarks via the MyLibrary Server WebDAV bridge in 1 request.
     */
    suspend fun fetchAllServerWebDavBookmarks(): Result<Map<String, BookmarkState>> =
        withServerFailover { base ->
            val req = Request.Builder().url("$base/api/audiobook/?webdav_bookmarks=1").get().build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Server WebDAV list HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Server WebDAV list error"))
                }
                val out = mutableMapOf<String, BookmarkState>()
                val mapObj = json.optJSONObject("bookmarks")
                if (mapObj != null) {
                    val keys = mapObj.keys()
                    while (keys.hasNext()) {
                        val k = keys.next()
                        val itemObj = mapObj.optJSONObject(k) ?: continue
                        runCatching { BookmarkState.fromJson(itemObj, fallbackKey = k) }.getOrNull()?.let {
                            out[k] = it
                        }
                    }
                }
                out
            }
        }

    /**
     * Write `/webdav/Apps/Audiobooks/<bookKey>.json` directly via the MyLibrary Server WebDAV bridge.
     */
    suspend fun pushServerWebDavBookmark(state: BookmarkState): Result<Unit> =
        withServerFailover(respectOfflineCooldown = true) { base ->
            val body = JSONObject().apply {
                put("action", "put_webdav_bookmark")
                put("book_key", state.bookKey)
                put("bookmark", state.toJson())
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/audiobook/").post(body).build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                val json = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull()
                if (!resp.isSuccessful || json?.optBoolean("ok", false) != true) {
                    throw IOException(json?.optString("error") ?: "Server WebDAV PUT HTTP ${resp.code}")
                }
            }
        }

    suspend fun fetchBookmarkSyncStatus(itemId: String, includeHistory: Boolean = true): Result<BookmarkSyncStatus?> =
        withServerFailover { base ->
            val idEnc = URLEncoder.encode(itemId, "UTF-8")
            val inc = if (includeHistory) "1" else "0"
            val req = Request.Builder().url("$base/api/bookmark-sync/?item_id=$idEnc&include_history=$inc").get().build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Bookmark sync HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Bookmark sync status error"))
                }
                BookmarkSyncStatus.fromJson(json)
            }
        }

    suspend fun executeBookmarkSync(itemId: String, mode: String): Result<BookmarkSyncResult> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "sync")
                put("item_id", itemId)
                put("mode", mode)
                put("source_device", "android")
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/bookmark-sync/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Bookmark sync HTTP ${resp.code}"))
                }
                BookmarkSyncResult(
                    ok = true,
                    movedAudio = json.optBoolean("moved_audio", false),
                    movedEbook = json.optBoolean("moved_ebook", false),
                    newChapterIndex = json.optInt("new_chapter_index", 0),
                    newPositionSec = json.optDouble("new_position_sec", 0.0),
                    message = json.optString("message", "Synced!"),
                    status = BookmarkSyncStatus.fromJson(json.optJSONObject("status")),
                )
            }
        }

    suspend fun revertBookmarkSync(historyId: Int): Result<BookmarkSyncResult> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "revert")
                put("history_id", historyId)
                put("source_device", "android")
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/bookmark-sync/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Revert HTTP ${resp.code}"))
                }
                BookmarkSyncResult(
                    ok = true,
                    movedAudio = json.optBoolean("moved_audio", false),
                    movedEbook = json.optBoolean("moved_ebook", false),
                    newChapterIndex = json.optInt("new_chapter_index", 0),
                    newPositionSec = json.optDouble("new_position_sec", 0.0),
                    message = json.optString("message", "Reverted!"),
                    status = BookmarkSyncStatus.fromJson(json.optJSONObject("status")),
                )
            }
        }

    suspend fun searchEbooksForLink(audioItemId: String, query: String = "__auto__"): Result<EbookLinkSearchResult> =
        withServerFailover { base ->
            val idEnc = URLEncoder.encode(audioItemId, "UTF-8")
            val qEnc = URLEncoder.encode(query.ifBlank { "__auto__" }, "UTF-8")
            val req = Request.Builder().url("$base/api/bookmark-sync/?item_id=$idEnc&search_ebooks=$qEnc").get().build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Search ebooks HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Search ebooks failed"))
                }
                val cArr = json.optJSONArray("candidates") ?: JSONArray()
                val cands = buildList {
                    for (i in 0 until cArr.length()) {
                        cArr.optJSONObject(i)?.let { add(EbookLinkCandidate.fromJson(it)) }
                    }
                }
                val pArr = json.optJSONArray("moon_po_files") ?: JSONArray()
                val pos = buildList {
                    for (i in 0 until pArr.length()) {
                        pArr.optJSONObject(i)?.let { add(MoonPoOption.fromJson(it)) }
                    }
                }
                EbookLinkSearchResult(
                    query = json.optString("query", ""),
                    candidates = cands,
                    moonPoFiles = pos,
                )
            }
        }

    suspend fun setAudiobookEbookLink(
        audioItemId: String,
        bookItemId: String,
        epubFileId: String = "",
        epubFileName: String = "",
        moonPoFile: String = "",
    ): Result<Pair<String, BookmarkSyncStatus?>> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "set_link")
                put("item_id", audioItemId)
                put("book_item_id", bookItemId)
                if (epubFileId.isNotBlank()) put("epub_file_id", epubFileId)
                if (epubFileName.isNotBlank()) put("epub_file_name", epubFileName)
                if (moonPoFile.isNotBlank()) put("moon_po_file", moonPoFile)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/bookmark-sync/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Set ebook link HTTP ${resp.code}"))
                }
                val msg = json.optString("message", "Saved ebook link in bookmark.")
                val st = BookmarkSyncStatus.fromJson(json.optJSONObject("status"))
                msg to st
            }
        }

    suspend fun deleteAudiobookEbookLink(audioItemId: String): Result<Pair<String, BookmarkSyncStatus?>> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "delete_link")
                put("item_id", audioItemId)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/bookmark-sync/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Delete ebook link HTTP ${resp.code}"))
                }
                val msg = json.optString("message", "Deleted ebook link from bookmark.")
                val st = BookmarkSyncStatus.fromJson(json.optJSONObject("status"))
                msg to st
            }
        }

    suspend fun autoDetectAudiobookEbookLink(audioItemId: String): Result<Pair<String, BookmarkSyncStatus?>> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", "auto_link")
                put("item_id", audioItemId)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/bookmark-sync/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Auto-link HTTP ${resp.code}"))
                }
                val msg = json.optString("message", "Auto-linked ebook in bookmark.")
                val st = BookmarkSyncStatus.fromJson(json.optJSONObject("status"))
                msg to st
            }
        }

    private fun parseReadToMeJobsArray(arr: JSONArray?): List<ReadToMeJob> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                arr.optJSONObject(i)?.let { add(ReadToMeJob.fromJson(it)) }
            }
        }
    }

    suspend fun fetchReadToMeQueue(): Result<Pair<List<ReadToMeJob>, List<ReadToMeJob>>> =
        withServerFailover(respectOfflineCooldown = true) { base ->
            val req = Request.Builder().url("$base/api/read-to-me/").get().build()
            clientForUrl(base).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Read-to-Me HTTP ${resp.code}")
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Read-to-Me status error"))
                }
                val activeQ = parseReadToMeJobsArray(json.optJSONArray("active_queue"))
                val jobs = parseReadToMeJobsArray(json.optJSONArray("jobs"))
                val effectiveActive = if (activeQ.isNotEmpty()) activeQ else jobs.filter { it.isRunningOrQueued }
                effectiveActive to jobs
            }
        }

    suspend fun controlReadToMeJob(
        action: String,
        jobId: Int = 0,
        bookItemId: String = "",
        voice: String = "auto",
        rate: String = "+0%",
    ): Result<Pair<List<ReadToMeJob>, List<ReadToMeJob>>> =
        withServerFailover { base ->
            val body = JSONObject().apply {
                put("action", action)
                if (jobId > 0) put("job_id", jobId)
                if (bookItemId.isNotBlank()) put("book_item_id", bookItemId)
                if (voice.isNotBlank()) put("voice", voice)
                if (rate.isNotBlank()) put("rate", rate)
            }.toString().toRequestBody(jsonType)
            val req = Request.Builder().url("$base/api/read-to-me/").post(body).build()
            httpClient.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string().orEmpty())
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IOException(json.optString("error", "Read-to-Me action HTTP ${resp.code}"))
                }
                val activeQ = parseReadToMeJobsArray(json.optJSONArray("active_queue"))
                val jobs = parseReadToMeJobsArray(json.optJSONArray("jobs"))
                val effectiveActive = if (activeQ.isNotEmpty()) activeQ else jobs.filter { it.isRunningOrQueued }
                effectiveActive to jobs
            }
        }
}
