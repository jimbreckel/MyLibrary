package com.mylibrary.video.data

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject

data class VideoAppSettings(
    val myLibraryLanUrl: String = "http://192.168.1.43:8080/mylibrary",
    val myLibraryExternalUrl: String = "",
    val webDavEnabled: Boolean = true,
    val webDavLanUrl: String = "http://192.168.1.43:5005/common/webdav",
    val webDavExternalUrl: String = "http://217.180.204.68:2005/common/webdav",
    val webDavSubpath: String = "Apps/Videos",
    val webDavUsername: String = "jmbreckel",
    val webDavPassword: String = "",
    val autoAdvanceNextLesson: Boolean = true,
    val autoSyncOnReconnect: Boolean = true,
    val autoCheckUpdates: Boolean = true,
    val hiddenVideos: List<HiddenPhoneVideo> = emptyList(),
) {
    fun isVideoHidden(id: String, webdavKey: String = ""): Boolean {
        if (hiddenVideos.isEmpty()) return false
        return hiddenVideos.any { h ->
            (id.isNotBlank() && h.id == id) ||
                (webdavKey.isNotBlank() && h.webdavKey == webdavKey)
        }
    }
}

class VideoSettingsStore(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("mylibrary_video_settings", Context.MODE_PRIVATE)

    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<VideoAppSettings> = _settings.asStateFlow()

    val current: VideoAppSettings get() = _settings.value

    private fun load(): VideoAppSettings {
        val hiddenList = buildList {
            val rawHidden = prefs.getString("hidden_videos_json", "") ?: ""
            if (rawHidden.isNotBlank()) {
                runCatching {
                    val arr = JSONArray(rawHidden)
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val hid = o.optString("id", "")
                        val hkey = o.optString("webdav_key", "")
                        if (hid.isNotBlank() || hkey.isNotBlank()) {
                            add(
                                HiddenPhoneVideo(
                                    id = hid,
                                    webdavKey = hkey,
                                    title = o.optString("title", hid.ifBlank { hkey }),
                                    authors = o.optString("authors", ""),
                                )
                            )
                        }
                    }
                }
            }
        }
        return VideoAppSettings(
            myLibraryLanUrl = prefs.getString("mylibrary_lan_url", "http://192.168.1.43:8080/mylibrary")
                ?.trimEnd('/') ?: "http://192.168.1.43:8080/mylibrary",
            myLibraryExternalUrl = prefs.getString("mylibrary_ext_url", "")?.trimEnd('/') ?: "",
            webDavEnabled = prefs.getBoolean("webdav_enabled", true),
            webDavLanUrl = prefs.getString("webdav_lan_url", "http://192.168.1.43:5005/common/webdav")
                ?.trimEnd('/') ?: "http://192.168.1.43:5005/common/webdav",
            webDavExternalUrl = prefs.getString("webdav_ext_url", "http://217.180.204.68:2005/common/webdav")
                ?.trimEnd('/') ?: "http://217.180.204.68:2005/common/webdav",
            webDavSubpath = prefs.getString("webdav_subpath", "Apps/Videos")
                ?.trim('/') ?: "Apps/Videos",
            webDavUsername = prefs.getString("webdav_username", "jmbreckel") ?: "jmbreckel",
            webDavPassword = prefs.getString("webdav_password", "") ?: "",
            autoAdvanceNextLesson = prefs.getBoolean("auto_advance_next_lesson", true),
            autoSyncOnReconnect = prefs.getBoolean("auto_sync_on_reconnect", true),
            autoCheckUpdates = prefs.getBoolean("auto_check_updates", true),
            hiddenVideos = hiddenList,
        )
    }

    fun update(transform: (VideoAppSettings) -> VideoAppSettings) {
        val next = transform(_settings.value)
        val hiddenJson = JSONArray().apply {
            next.hiddenVideos.forEach { hv ->
                put(
                    JSONObject().apply {
                        put("id", hv.id)
                        put("webdav_key", hv.webdavKey)
                        put("title", hv.title)
                        put("authors", hv.authors)
                    }
                )
            }
        }.toString()

        prefs.edit()
            .putString("mylibrary_lan_url", next.myLibraryLanUrl.trim().trimEnd('/'))
            .putString("mylibrary_ext_url", next.myLibraryExternalUrl.trim().trimEnd('/'))
            .putBoolean("webdav_enabled", next.webDavEnabled)
            .putString("webdav_lan_url", next.webDavLanUrl.trim().trimEnd('/'))
            .putString("webdav_ext_url", next.webDavExternalUrl.trim().trimEnd('/'))
            .putString("webdav_subpath", next.webDavSubpath.trim().trim('/'))
            .putString("webdav_username", next.webDavUsername.trim())
            .putString("webdav_password", next.webDavPassword)
            .putBoolean("auto_advance_next_lesson", next.autoAdvanceNextLesson)
            .putBoolean("auto_sync_on_reconnect", next.autoSyncOnReconnect)
            .putBoolean("auto_check_updates", next.autoCheckUpdates)
            .putString("hidden_videos_json", hiddenJson)
            .apply()
        _settings.value = load()
    }

    fun hideVideoOnPhone(course: VideoCourseSummary) {
        update { s ->
            val filtered = s.hiddenVideos.filterNot {
                (course.id.isNotBlank() && it.id == course.id) ||
                    (course.webdavKey.isNotBlank() && it.webdavKey == course.webdavKey)
            }
            s.copy(
                hiddenVideos = listOf(
                    HiddenPhoneVideo(
                        id = course.id,
                        webdavKey = course.webdavKey,
                        title = course.title,
                        authors = course.authors,
                    )
                ) + filtered
            )
        }
    }

    fun restoreHiddenVideo(entry: HiddenPhoneVideo) {
        update { s ->
            s.copy(
                hiddenVideos = s.hiddenVideos.filterNot {
                    (entry.id.isNotBlank() && it.id == entry.id) ||
                        (entry.webdavKey.isNotBlank() && it.webdavKey == entry.webdavKey)
                }
            )
        }
    }

    fun restoreAllHiddenVideos() {
        update { s -> s.copy(hiddenVideos = emptyList()) }
    }
}
