package com.mylibrary.music.data

import android.content.Context
import android.os.Environment
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import okhttp3.Credentials
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.TimeUnit

class MusicDownloadManager(
    context: Context,
    private val settingsStore: MusicSettingsStore,
) {
    private val musicDir: File = (context.getExternalFilesDir(Environment.DIRECTORY_MUSIC)
        ?: File(context.filesDir, "offline_music")).apply { mkdirs() }
    private val manifestFile = File(musicDir, "offline_manifest.json")

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private val _offlineTracks = MutableStateFlow<List<MusicTrack>>(loadManifest())
    val offlineTracks: StateFlow<List<MusicTrack>> = _offlineTracks.asStateFlow()

    private val _offlineIds = MutableStateFlow(_offlineTracks.value.map { it.id }.toSet())
    val offlineIds: StateFlow<Set<String>> = _offlineIds.asStateFlow()

    fun localFileForTrack(trackId: String, format: String = "MP3"): File {
        val ext = format.lowercase().ifBlank { "mp3" }
        return File(musicDir, "$trackId.$ext")
    }

    fun resolvePlayableUri(track: MusicTrack): String {
        val existing = musicDir.listFiles()?.firstOrNull {
            it.isFile && !it.name.endsWith(".part") && it.nameWithoutExtension == track.id
        }
        return if (existing != null && existing.length() > 0L) {
            existing.toURI().toString()
        } else {
            track.streamUrl
        }
    }

    private fun loadManifest(): List<MusicTrack> {
        if (!manifestFile.exists()) return emptyList()
        return try {
            val arr = JSONArray(manifestFile.readText(Charsets.UTF_8))
            buildList {
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    val id = o.optString("id", "")
                    val fmt = o.optString("format", "MP3")
                    val f = localFileForTrack(id, fmt)
                    if (id.isNotBlank() && f.exists() && f.length() > 0L) {
                        add(
                            MusicTrack(
                                id = id,
                                albumId = o.optString("albumId", ""),
                                title = o.optString("title", "Offline Song"),
                                artist = o.optString("artist", "Unknown Artist"),
                                album = o.optString("album", ""),
                                genre = o.optString("genre", ""),
                                year = o.optString("year", ""),
                                trackNum = o.optInt("trackNum", 0),
                                sizeBytes = f.length(),
                                durationSec = o.optInt("durationSec", 0),
                                durationLabel = o.optString("durationLabel", ""),
                                format = fmt,
                                containerKind = "offline",
                                streamUrl = f.toURI().toString(),
                                coverUrl = o.optString("coverUrl", ""),
                            )
                        )
                    }
                }
            }
        } catch (_: Throwable) {
            emptyList()
        }
    }

    @Synchronized
    private fun persistManifest(tracks: List<MusicTrack>) {
        val arr = JSONArray()
        for (t in tracks) {
            arr.put(
                JSONObject()
                    .put("id", t.id)
                    .put("albumId", t.albumId)
                    .put("title", t.title)
                    .put("artist", t.artist)
                    .put("album", t.album)
                    .put("genre", t.genre)
                    .put("year", t.year)
                    .put("trackNum", t.trackNum)
                    .put("durationSec", t.durationSec)
                    .put("durationLabel", t.durationLabel)
                    .put("format", t.format)
                    .put("coverUrl", t.coverUrl)
            )
        }
        val tmp = File(musicDir, "offline_manifest.json.tmp")
        tmp.writeText(arr.toString(), Charsets.UTF_8)
        if (!tmp.renameTo(manifestFile)) {
            tmp.copyTo(manifestFile, overwrite = true)
            tmp.delete()
        }
        _offlineTracks.value = tracks
        _offlineIds.value = tracks.map { it.id }.toSet()
    }

    suspend fun downloadTrack(track: MusicTrack): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            if (track.streamUrl.isBlank()) throw IOException("Missing stream URL")
            val dest = localFileForTrack(track.id, track.format)
            if (dest.exists() && dest.length() > 0L) {
                val cur = _offlineTracks.value.filterNot { it.id == track.id } + track.copy(streamUrl = dest.toURI().toString())
                persistManifest(cur)
                return@runCatching dest
            }

            val part = File(musicDir, "${dest.name}.part")
            val s = settingsStore.current
            val reqBuilder = Request.Builder().url(track.streamUrl).get()
            if (s.serverUsername.isNotBlank() || s.serverPassword.isNotBlank()) {
                reqBuilder.header("Authorization", Credentials.basic(s.serverUsername, s.serverPassword))
            }

            httpClient.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Download failed: HTTP ${resp.code}")
                val body = resp.body ?: throw IOException("Empty audio response")
                body.byteStream().use { input ->
                    FileOutputStream(part).use { out ->
                        val buf = ByteArray(65536)
                        var n: Int
                        while (input.read(buf).also { n = it } != -1) {
                            out.write(buf, 0, n)
                        }
                    }
                }
            }
            if (!part.renameTo(dest)) {
                part.copyTo(dest, overwrite = true)
                part.delete()
            }
            val updated = _offlineTracks.value.filterNot { it.id == track.id } +
                track.copy(sizeBytes = dest.length(), streamUrl = dest.toURI().toString())
            persistManifest(updated)
            dest
        }
    }

    suspend fun removeOfflineTrack(trackId: String) = withContext(Dispatchers.IO) {
        musicDir.listFiles()?.filter { it.nameWithoutExtension == trackId }?.forEach { it.delete() }
        persistManifest(_offlineTracks.value.filterNot { it.id == trackId })
    }

    suspend fun clearAllOffline() = withContext(Dispatchers.IO) {
        musicDir.listFiles()?.filter { it.isFile && it.name != "offline_manifest.json" }?.forEach { it.delete() }
        persistManifest(emptyList())
    }
}
