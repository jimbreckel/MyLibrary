package com.mylibrary.music.data

import android.net.Uri
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Credentials
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class MusicApiClient(private val settingsStore: MusicSettingsStore) {

    private val lanProbeClient = OkHttpClient.Builder()
        .connectTimeout(3500, TimeUnit.MILLISECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private val extClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(35, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    @Volatile
    private var activeBaseCache: String? = null

    fun candidateServerUrls(): List<String> {
        val s = settingsStore.current
        return listOfNotNull(
            s.lanServerUrl.takeIf { it.isNotBlank() },
            s.externalServerUrl.takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()
    }

    fun resolveAbsoluteUrl(relOrAbs: String, baseUrl: String): String {
        if (relOrAbs.startsWith("http://") || relOrAbs.startsWith("https://")) return relOrAbs
        val parsed = Uri.parse(baseUrl)
        val origin = "${parsed.scheme}://${parsed.authority}"
        return if (relOrAbs.startsWith("/")) "$origin$relOrAbs" else "$baseUrl/$relOrAbs"
    }

    fun activeBaseOrDefault(): String =
        activeBaseCache ?: candidateServerUrls().firstOrNull() ?: "http://192.168.1.43:8080/mylibrary"

    private fun applyAuth(builder: Request.Builder) {
        val s = settingsStore.current
        if (s.serverUsername.isNotBlank() || s.serverPassword.isNotBlank()) {
            builder.header("Authorization", Credentials.basic(s.serverUsername, s.serverPassword))
        }
    }

    private fun executeWithFailover(pathAndQuery: String, postJson: JSONObject? = null): Pair<String, JSONObject> {
        val candidates = candidateServerUrls()
        if (candidates.isEmpty()) throw IOException("No MyLibrary Server URL configured in Settings.")
        var lastError: Throwable? = null

        val ordered = activeBaseCache?.let { cached ->
            if (cached in candidates) listOf(cached) + candidates.filterNot { it == cached } else candidates
        } ?: candidates

        for ((idx, base) in ordered.withIndex()) {
            val client = if (idx == 0 && base == settingsStore.current.lanServerUrl) lanProbeClient else extClient
            try {
                val url = "$base$pathAndQuery"
                val reqBuilder = Request.Builder().url(url)
                applyAuth(reqBuilder)
                if (postJson != null) {
                    reqBuilder.post(postJson.toString().toRequestBody("application/json; charset=utf-8".toMediaType()))
                } else {
                    reqBuilder.get()
                }
                client.newCall(reqBuilder.build()).execute().use { resp ->
                    val bodyStr = resp.body?.string().orEmpty()
                    if (!resp.isSuccessful) {
                        throw IOException("HTTP ${resp.code}: ${bodyStr.take(180)}")
                    }
                    activeBaseCache = base
                    return base to JSONObject(bodyStr)
                }
            } catch (e: Throwable) {
                lastError = e
            }
        }
        throw (lastError ?: IOException("Unable to reach MyLibrary Music server."))
    }

    private fun parseSummary(obj: JSONObject?): MusicSummary? {
        if (obj == null) return null
        val genresArr = obj.optJSONArray("genres") ?: JSONArray()
        val genres = buildList {
            for (i in 0 until genresArr.length()) {
                val g = genresArr.optJSONObject(i) ?: continue
                val name = g.optString("name", "").trim()
                if (name.isNotEmpty()) {
                    add(MusicGenre(name = name, count = g.optInt("count", 0)))
                }
            }
        }
        return MusicSummary(
            totalTracks = obj.optInt("total_tracks", 0),
            totalAlbums = obj.optInt("total_albums", 0),
            totalArtists = obj.optInt("total_artists", 0),
            genres = genres,
        )
    }

    private fun parseTrack(obj: JSONObject, base: String): MusicTrack {
        val rawStream = obj.optString("stream_url", "")
        val rawCover = obj.optString("cover_url", "")
        return MusicTrack(
            id = obj.optString("id", ""),
            albumId = obj.optString("album_id", ""),
            title = obj.optString("title", "Unknown Track"),
            artist = obj.optString("artist", "Unknown Artist"),
            album = obj.optString("album", ""),
            genre = obj.optString("genre", ""),
            year = obj.optString("year", ""),
            trackNum = obj.optInt("track_num", 0),
            sizeBytes = obj.optLong("size_bytes", 0L),
            durationSec = obj.optInt("duration_sec", 0),
            durationLabel = obj.optString("duration_label", ""),
            format = obj.optString("format", "MP3"),
            containerKind = obj.optString("container_kind", "file"),
            streamUrl = if (rawStream.isNotBlank()) resolveAbsoluteUrl(rawStream, base) else "",
            coverUrl = if (rawCover.isNotBlank()) resolveAbsoluteUrl(rawCover, base) else "",
        )
    }

    private fun parseAlbum(obj: JSONObject, base: String): MusicAlbum {
        val rawCover = obj.optString("cover_url", "")
        return MusicAlbum(
            id = obj.optString("id", ""),
            title = obj.optString("title", "Unknown Album"),
            artist = obj.optString("artist", "Various Artists"),
            genre = obj.optString("genre", ""),
            year = obj.optString("year", ""),
            containerKind = obj.optString("container_kind", "folder"),
            tracksCount = obj.optInt("tracks_count", 0),
            totalBytes = obj.optLong("total_bytes", 0L),
            durationSec = obj.optInt("duration_sec", 0),
            durationLabel = obj.optString("duration_label", ""),
            coverUrl = if (rawCover.isNotBlank()) resolveAbsoluteUrl(rawCover, base) else "",
        )
    }

    suspend fun fetchTracks(
        query: String = "",
        artist: String = "",
        genre: String = "",
        sort: String = "",
        page: Int = 1,
        perPage: Int = 100,
    ): Result<MusicPageResult<MusicTrack>> = withContext(Dispatchers.IO) {
        runCatching {
            val qs = Uri.Builder()
                .appendQueryParameter("mode", "tracks")
                .appendQueryParameter("page", page.toString())
                .appendQueryParameter("per_page", perPage.toString())
                .apply {
                    if (query.isNotBlank()) appendQueryParameter("q", query)
                    if (artist.isNotBlank()) appendQueryParameter("artist", artist)
                    if (genre.isNotBlank()) appendQueryParameter("genre", genre)
                    if (sort.isNotBlank()) appendQueryParameter("sort", sort)
                }
                .build()
                .encodedQuery
            val (base, json) = executeWithFailover("/api/music/?$qs")
            val arr = json.optJSONArray("items") ?: JSONArray()
            val items = buildList {
                for (i in 0 until arr.length()) {
                    arr.optJSONObject(i)?.let { add(parseTrack(it, base)) }
                }
            }
            MusicPageResult(
                items = items,
                total = json.optInt("total", items.size),
                page = json.optInt("page", page),
                hasMore = json.optBoolean("has_more", false),
                summary = parseSummary(json.optJSONObject("summary")),
            )
        }
    }

    suspend fun fetchAlbums(
        query: String = "",
        artist: String = "",
        genre: String = "",
        sort: String = "",
        page: Int = 1,
        perPage: Int = 80,
    ): Result<MusicPageResult<MusicAlbum>> = withContext(Dispatchers.IO) {
        runCatching {
            val qs = Uri.Builder()
                .appendQueryParameter("mode", "albums")
                .appendQueryParameter("page", page.toString())
                .appendQueryParameter("per_page", perPage.toString())
                .apply {
                    if (query.isNotBlank()) appendQueryParameter("q", query)
                    if (artist.isNotBlank()) appendQueryParameter("artist", artist)
                    if (genre.isNotBlank()) appendQueryParameter("genre", genre)
                    if (sort.isNotBlank()) appendQueryParameter("sort", sort)
                }
                .build()
                .encodedQuery
            val (base, json) = executeWithFailover("/api/music/?$qs")
            val arr = json.optJSONArray("items") ?: JSONArray()
            val items = buildList {
                for (i in 0 until arr.length()) {
                    arr.optJSONObject(i)?.let { add(parseAlbum(it, base)) }
                }
            }
            MusicPageResult(
                items = items,
                total = json.optInt("total", items.size),
                page = json.optInt("page", page),
                hasMore = json.optBoolean("has_more", false),
                summary = parseSummary(json.optJSONObject("summary")),
            )
        }
    }

    suspend fun fetchArtists(
        query: String = "",
        page: Int = 1,
        perPage: Int = 120,
    ): Result<MusicPageResult<MusicArtist>> = withContext(Dispatchers.IO) {
        runCatching {
            val qs = Uri.Builder()
                .appendQueryParameter("mode", "artists")
                .appendQueryParameter("page", page.toString())
                .appendQueryParameter("per_page", perPage.toString())
                .apply {
                    if (query.isNotBlank()) appendQueryParameter("q", query)
                }
                .build()
                .encodedQuery
            val (_, json) = executeWithFailover("/api/music/?$qs")
            val arr = json.optJSONArray("items") ?: JSONArray()
            val items = buildList {
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    add(
                        MusicArtist(
                            name = o.optString("name", "Unknown Artist"),
                            tracksCount = o.optInt("tracks_count", 0),
                            albumsCount = o.optInt("albums_count", 0),
                        )
                    )
                }
            }
            MusicPageResult(
                items = items,
                total = json.optInt("total", items.size),
                page = json.optInt("page", page),
                hasMore = json.optBoolean("has_more", false),
                summary = parseSummary(json.optJSONObject("summary")),
            )
        }
    }

    suspend fun fetchAlbumDetail(albumId: String): Result<Pair<MusicAlbum, List<MusicTrack>>> =
        withContext(Dispatchers.IO) {
            runCatching {
                val qs = Uri.Builder()
                    .appendQueryParameter("album_id", albumId)
                    .appendQueryParameter("album_detail", "1")
                    .build()
                    .encodedQuery
                val (base, json) = executeWithFailover("/api/music/?$qs")
                val alb = parseAlbum(json.getJSONObject("album"), base)
                val arr = json.optJSONArray("tracks") ?: JSONArray()
                val tracks = buildList {
                    for (i in 0 until arr.length()) {
                        arr.optJSONObject(i)?.let { add(parseTrack(it, base)) }
                    }
                }
                alb to tracks
            }
        }

    suspend fun rescanServer(): Result<MusicSummary?> = withContext(Dispatchers.IO) {
        runCatching {
            val payload = JSONObject().put("action", "refresh")
            val (_, json) = executeWithFailover("/api/music/", postJson = payload)
            parseSummary(json.optJSONObject("summary"))
        }
    }

    suspend fun promoteAlbumToAudiobooks(albumId: String): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            val payload = JSONObject()
                .put("action", "move_to_audiobooks")
                .put("album_id", albumId)
            val (_, json) = executeWithFailover("/api/music/", postJson = payload)
            if (!json.optBoolean("ok", false)) {
                throw IOException(json.optString("error", "Failed to move album to Audiobooks."))
            }
            json.optString("message", "Moved to Audiobooks!")
        }
    }
}
