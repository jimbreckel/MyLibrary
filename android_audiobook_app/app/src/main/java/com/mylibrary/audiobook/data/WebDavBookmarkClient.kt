package com.mylibrary.audiobook.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Credentials
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Two-way WebDAV client targeting Synology WebDAV (`U:\webdav\Apps\Audiobooks` -> `/common/webdav/Apps/Audiobooks`).
 * Automatically attempts the LAN endpoint first (fast 3s connect timeout) and seamlessly falls back
 * to the external URL when away from home Wi-Fi.
 */
class WebDavBookmarkClient(
    private val settingsStore: SettingsStore
) {
    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(3500, TimeUnit.MILLISECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(10, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    @Volatile
    private var lastWorkingBaseUrl: String? = null

    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    private fun candidateBaseUrls(s: AppSettings): List<String> {
        val raw = listOfNotNull(
            lastWorkingBaseUrl,
            s.webDavLanUrl.takeIf { it.isNotBlank() },
            s.webDavExternalUrl.takeIf { it.isNotBlank() },
        ).map { it.trimEnd('/') }.distinct()
        return raw
    }

    private fun authHeader(s: AppSettings): String? {
        if (s.webDavUsername.isBlank() && s.webDavPassword.isBlank()) return null
        return Credentials.basic(s.webDavUsername, s.webDavPassword)
    }

    private fun buildFolderUrl(baseUrl: String, subpath: String): String {
        val cleanSub = subpath.trim('/')
        return if (cleanSub.isEmpty()) "$baseUrl/" else "$baseUrl/$cleanSub/"
    }

    private fun buildFileUrl(baseUrl: String, subpath: String, bookKey: String): String {
        val safeName = URLEncoder.encode("$bookKey.json", "UTF-8").replace("+", "%20")
        return buildFolderUrl(baseUrl, subpath) + safeName
    }

    private suspend fun <T> withFailover(block: (baseUrl: String, s: AppSettings) -> T): Result<T> =
        withContext(Dispatchers.IO) {
            val s = settingsStore.current
            if (!s.webDavEnabled) return@withContext Result.failure(IOException("WebDAV sync is disabled"))
            val bases = candidateBaseUrls(s)
            if (bases.isEmpty()) return@withContext Result.failure(IOException("No WebDAV URL configured"))
            var lastErr: Throwable = IOException("WebDAV unreachable")
            var authErr: Throwable? = null
            for (base in bases) {
                try {
                    val res = block(base, s)
                    lastWorkingBaseUrl = base
                    return@withContext Result.success(res)
                } catch (e: Throwable) {
                    val msg = e.message.orEmpty()
                    if (msg.contains("auth failed", ignoreCase = true) || msg.contains("HTTP 401") || msg.contains("HTTP 403")) {
                        authErr = IOException(
                            if (s.webDavPassword.isBlank()) {
                                "Direct Synology WebDAV requires your WebDAV password in Settings (MyLibrary Server LAN sync works without one)"
                            } else {
                                "Synology WebDAV rejected username/password ($msg)"
                            }
                        )
                        // Do not fail over to external WAN IP if LAN rejected blank/wrong credentials
                        break
                    }
                    lastErr = e
                }
            }
            Result.failure(authErr ?: lastErr)
        }

    private fun ensureRemoteDir(baseUrl: String, s: AppSettings) {
        val segments = s.webDavSubpath.trim('/').split('/').filter { it.isNotBlank() }
        var cur = baseUrl
        val auth = authHeader(s)
        for (seg in segments) {
            cur = "$cur/$seg"
            val req = Request.Builder()
                .url("$cur/")
                .method("MKCOL", ByteArray(0).toRequestBody(null))
                .apply { if (auth != null) header("Authorization", auth) }
                .build()
            client.newCall(req).execute().use { resp ->
                // 201 Created, 405 Already Exists, 301/409 ok
                if (resp.code == 401 || resp.code == 403) {
                    throw IOException("WebDAV auth failed (HTTP ${resp.code})")
                }
            }
        }
    }

    suspend fun testConnection(): Result<String> = withFailover { baseUrl, s ->
        ensureRemoteDir(baseUrl, s)
        val folderUrl = buildFolderUrl(baseUrl, s.webDavSubpath)
        val auth = authHeader(s)
        val req = Request.Builder()
            .url(folderUrl)
            .method("PROPFIND", ByteArray(0).toRequestBody(null))
            .header("Depth", "1")
            .apply { if (auth != null) header("Authorization", auth) }
            .build()
        client.newCall(req).execute().use { resp ->
            if (resp.code == 207 || resp.isSuccessful) {
                val body = resp.body?.string().orEmpty()
                val jsonCount = Regex("\\.json</", RegexOption.IGNORE_CASE).findAll(body).count()
                "Connected to $folderUrl (HTTP ${resp.code}, $jsonCount bookmark file(s))"
            } else {
                throw IOException("WebDAV HTTP ${resp.code}: ${resp.message}")
            }
        }
    }

    suspend fun fetchBookmark(bookKey: String): Result<BookmarkState?> = withFailover { baseUrl, s ->
        val url = buildFileUrl(baseUrl, s.webDavSubpath, bookKey)
        val auth = authHeader(s)
        val req = Request.Builder()
            .url(url)
            .get()
            .apply { if (auth != null) header("Authorization", auth) }
            .build()
        client.newCall(req).execute().use { resp ->
            when {
                resp.code == 404 -> null
                resp.code == 401 || resp.code == 403 -> throw IOException("WebDAV auth failed (HTTP ${resp.code})")
                resp.isSuccessful -> {
                    val txt = resp.body?.string().orEmpty()
                    if (txt.isBlank()) null else BookmarkState.fromJson(JSONObject(txt), fallbackKey = bookKey)
                }
                else -> throw IOException("WebDAV GET HTTP ${resp.code}")
            }
        }
    }

    suspend fun pushBookmark(state: BookmarkState): Result<Unit> = withFailover { baseUrl, s ->
        val url = buildFileUrl(baseUrl, s.webDavSubpath, state.bookKey)
        val auth = authHeader(s)
        val payload = state.toJson().toString(2).toRequestBody(jsonMediaType)

        fun doPut(): Int {
            val req = Request.Builder()
                .url(url)
                .put(payload)
                .apply { if (auth != null) header("Authorization", auth) }
                .build()
            client.newCall(req).execute().use { return it.code }
        }

        var code = doPut()
        if (code == 404 || code == 409) {
            ensureRemoteDir(baseUrl, s)
            code = doPut()
        }
        if (code !in 200..299) {
            throw IOException("WebDAV PUT HTTP $code")
        }
    }

    suspend fun listRemoteBookmarkKeys(): Result<List<String>> = withFailover { baseUrl, s ->
        val folderUrl = buildFolderUrl(baseUrl, s.webDavSubpath)
        val auth = authHeader(s)
        val req = Request.Builder()
            .url(folderUrl)
            .method("PROPFIND", ByteArray(0).toRequestBody(null))
            .header("Depth", "1")
            .apply { if (auth != null) header("Authorization", auth) }
            .build()
        client.newCall(req).execute().use { resp ->
            if (resp.code == 404) return@withFailover emptyList()
            if (resp.code != 207 && !resp.isSuccessful) {
                throw IOException("WebDAV PROPFIND HTTP ${resp.code}")
            }
            val xml = resp.body?.string().orEmpty()
            val hrefRegex = Regex("<(?:[a-zA-Z0-9_]+:)?href>([^<]+)</(?:[a-zA-Z0-9_]+:)?href>", RegexOption.IGNORE_CASE)
            hrefRegex.findAll(xml)
                .map { it.groupValues[1].trim() }
                .filter { it.endsWith(".json", ignoreCase = true) }
                .map { href ->
                    val name = href.substringAfterLast('/')
                    java.net.URLDecoder.decode(name, "UTF-8").removeSuffix(".json")
                }
                .distinct()
                .toList()
        }
    }
}
