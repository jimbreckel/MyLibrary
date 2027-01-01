package com.mylibrary.audiobook.data

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject

data class AppSettings(
    val myLibraryLanUrl: String = "http://192.168.1.43:8080/mylibrary",
    val myLibraryExternalUrl: String = "",
    val webDavEnabled: Boolean = true,
    val webDavLanUrl: String = "http://192.168.1.43:5005/common/webdav",
    val webDavExternalUrl: String = "http://217.180.204.68:2005/common/webdav",
    val webDavSubpath: String = "Apps/Audiobooks",
    val webDavUsername: String = "jmbreckel",
    val webDavPassword: String = "",
    val defaultSleepMinutes: Int = 30,
    val shakeToExtendSleep: Boolean = true,
    val shakeExtendMinutes: Int = 10,
    val smartAutoRewind: Boolean = true,
    val autoBookmarkBeforeJump: Boolean = true,
    val chapterPauseSeconds: Int = 5,
    val volumeBoostDb: Int = 0,
    val skipSilence: Boolean = false,
    val bluetoothSkipSeeksInsteadOfChapter: Boolean = true,
    val autoSyncOnReconnect: Boolean = true,
    val autoCheckUpdates: Boolean = true,
    val autoSyncWebDav: Boolean = true,
    val localFolderUris: List<String> = emptyList(),
    val collapsedShelfGroups: Set<String> = setOf("publishers"),
    val tagShelfSortMode: String = "count",
    val autoUpdatePartialRtmOnWifi: Boolean = true,
    val autoDownloadCompletedRtmOnWifi: Boolean = false,
    val autoPruneFinishedDownloadsDays: Int = 0,
    val moonAutoSyncMode: String = "notify",
    val featureShelvesTab: Boolean = true,
    val featureReadToMe: Boolean = true,
    val featureMoonSync: Boolean = true,
    val featureOfflineChapterBadges: Boolean = true,
    val featureCarBedsideMode: Boolean = true,
    val featureSceneIllustrations: Boolean = true,
    val hiddenBooks: List<HiddenPhoneBook> = emptyList(),
) {
    fun isBookHidden(book: Audiobook): Boolean =
        isBookHidden(id = book.id, webdavKey = book.webdavKey)

    fun isBookHidden(id: String, webdavKey: String = ""): Boolean {
        if (hiddenBooks.isEmpty()) return false
        return hiddenBooks.any { h ->
            (id.isNotBlank() && h.id == id) ||
                (webdavKey.isNotBlank() && h.webdavKey == webdavKey)
        }
    }
}

class SettingsStore(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("mylibrary_audio_settings", Context.MODE_PRIVATE)

    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<AppSettings> = _settings.asStateFlow()

    val current: AppSettings get() = _settings.value

    private fun load(): AppSettings {
        val rawFolders = prefs.getStringSet("local_folder_uris", emptySet())?.toList()?.sorted() ?: emptyList()
        val hasSavedCollapsed = prefs.contains("collapsed_shelf_groups")
        val rawCollapsed = if (hasSavedCollapsed) {
            prefs.getStringSet("collapsed_shelf_groups", emptySet())?.toSet() ?: emptySet()
        } else {
            setOf("publishers")
        }
        val tagSort = prefs.getString("tag_shelf_sort_mode", "count") ?: "count"
        val hiddenList = buildList {
            val rawHidden = prefs.getString("hidden_books_json", "") ?: ""
            if (rawHidden.isNotBlank()) {
                runCatching {
                    val arr = JSONArray(rawHidden)
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val hid = o.optString("id", "")
                        val hkey = o.optString("webdav_key", "")
                        if (hid.isNotBlank() || hkey.isNotBlank()) {
                            add(
                                HiddenPhoneBook(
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
        return AppSettings(
            myLibraryLanUrl = prefs.getString("mylibrary_lan_url", "http://192.168.1.43:8080/mylibrary")
                ?.trimEnd('/') ?: "http://192.168.1.43:8080/mylibrary",
            myLibraryExternalUrl = prefs.getString("mylibrary_ext_url", "")?.trimEnd('/') ?: "",
            webDavEnabled = prefs.getBoolean("webdav_enabled", true),
            webDavLanUrl = prefs.getString("webdav_lan_url", "http://192.168.1.43:5005/common/webdav")
                ?.trimEnd('/') ?: "http://192.168.1.43:5005/common/webdav",
            webDavExternalUrl = prefs.getString("webdav_ext_url", "http://217.180.204.68:2005/common/webdav")
                ?.trimEnd('/') ?: "http://217.180.204.68:2005/common/webdav",
            webDavSubpath = prefs.getString("webdav_subpath", "Apps/Audiobooks")
                ?.trim('/') ?: "Apps/Audiobooks",
            webDavUsername = prefs.getString("webdav_username", "jmbreckel") ?: "jmbreckel",
            webDavPassword = prefs.getString("webdav_password", "") ?: "",
            defaultSleepMinutes = prefs.getInt("default_sleep_mins", 30).coerceIn(1, 480),
            shakeToExtendSleep = prefs.getBoolean("shake_to_extend_sleep", true),
            shakeExtendMinutes = prefs.getInt("shake_extend_mins", 10).coerceIn(1, 60),
            smartAutoRewind = prefs.getBoolean("smart_auto_rewind", true),
            autoBookmarkBeforeJump = prefs.getBoolean("auto_bookmark_before_jump", true),
            chapterPauseSeconds = prefs.getInt("chapter_pause_secs", 5).coerceIn(0, 30),
            volumeBoostDb = prefs.getInt("volume_boost_db", 0).coerceIn(0, 12),
            skipSilence = prefs.getBoolean("skip_silence", false),
            bluetoothSkipSeeksInsteadOfChapter = prefs.getBoolean("bt_skip_seeks", true),
            autoSyncOnReconnect = prefs.getBoolean("auto_sync_on_reconnect", true),
            autoCheckUpdates = prefs.getBoolean("auto_check_updates", true),
            autoSyncWebDav = prefs.getBoolean("auto_sync_webdav", true),
            localFolderUris = rawFolders,
            collapsedShelfGroups = rawCollapsed,
            tagShelfSortMode = tagSort,
            autoUpdatePartialRtmOnWifi = prefs.getBoolean("auto_update_partial_rtm_wifi", true),
            autoDownloadCompletedRtmOnWifi = prefs.getBoolean("auto_dl_completed_rtm_wifi", false),
            autoPruneFinishedDownloadsDays = prefs.getInt("auto_prune_finished_dl_days", 0).coerceIn(0, 365),
            moonAutoSyncMode = prefs.getString("moon_auto_sync_mode", "notify") ?: "notify",
            featureShelvesTab = prefs.getBoolean("feature_shelves_tab", true),
            featureReadToMe = prefs.getBoolean("feature_read_to_me", true),
            featureMoonSync = prefs.getBoolean("feature_moon_sync", true),
            featureOfflineChapterBadges = prefs.getBoolean("feature_offline_chapter_badges", true),
            featureCarBedsideMode = prefs.getBoolean("feature_car_bedside_mode", true),
            featureSceneIllustrations = prefs.getBoolean("feature_scene_illustrations", true),
            hiddenBooks = hiddenList,
        )
    }

    fun update(transform: (AppSettings) -> AppSettings) {
        val next = transform(_settings.value)
        val hiddenJson = JSONArray().apply {
            next.hiddenBooks.forEach { hb ->
                put(
                    JSONObject().apply {
                        put("id", hb.id)
                        put("webdav_key", hb.webdavKey)
                        put("title", hb.title)
                        put("authors", hb.authors)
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
            .putInt("default_sleep_mins", next.defaultSleepMinutes.coerceIn(1, 480))
            .putBoolean("shake_to_extend_sleep", next.shakeToExtendSleep)
            .putInt("shake_extend_mins", next.shakeExtendMinutes.coerceIn(1, 60))
            .putBoolean("smart_auto_rewind", next.smartAutoRewind)
            .putBoolean("auto_bookmark_before_jump", next.autoBookmarkBeforeJump)
            .putInt("chapter_pause_secs", next.chapterPauseSeconds.coerceIn(0, 30))
            .putInt("volume_boost_db", next.volumeBoostDb.coerceIn(0, 12))
            .putBoolean("skip_silence", next.skipSilence)
            .putBoolean("bt_skip_seeks", next.bluetoothSkipSeeksInsteadOfChapter)
            .putBoolean("auto_sync_on_reconnect", next.autoSyncOnReconnect)
            .putBoolean("auto_check_updates", next.autoCheckUpdates)
            .putBoolean("auto_sync_webdav", next.autoSyncWebDav)
            .putStringSet("local_folder_uris", next.localFolderUris.toSet())
            .putStringSet("collapsed_shelf_groups", next.collapsedShelfGroups.toSet())
            .putString("tag_shelf_sort_mode", next.tagShelfSortMode)
            .putBoolean("auto_update_partial_rtm_wifi", next.autoUpdatePartialRtmOnWifi)
            .putBoolean("auto_dl_completed_rtm_wifi", next.autoDownloadCompletedRtmOnWifi)
            .putInt("auto_prune_finished_dl_days", next.autoPruneFinishedDownloadsDays.coerceIn(0, 365))
            .putString("moon_auto_sync_mode", next.moonAutoSyncMode)
            .putBoolean("feature_shelves_tab", next.featureShelvesTab)
            .putBoolean("feature_read_to_me", next.featureReadToMe)
            .putBoolean("feature_moon_sync", next.featureMoonSync)
            .putBoolean("feature_offline_chapter_badges", next.featureOfflineChapterBadges)
            .putBoolean("feature_car_bedside_mode", next.featureCarBedsideMode)
            .putBoolean("feature_scene_illustrations", next.featureSceneIllustrations)
            .putString("hidden_books_json", hiddenJson)
            .apply()
        _settings.value = load()
    }

    fun setShelfGroupCollapsed(groupKey: String, collapsed: Boolean) {
        update { s ->
            val nextSet = if (collapsed) s.collapsedShelfGroups + groupKey else s.collapsedShelfGroups - groupKey
            s.copy(collapsedShelfGroups = nextSet)
        }
    }

    fun setAllShelfGroupsCollapsed(allKeys: Set<String>, collapsed: Boolean) {
        update { s ->
            s.copy(collapsedShelfGroups = if (collapsed) allKeys else emptySet())
        }
    }

    fun setTagShelfSortMode(mode: String) {
        update { s -> s.copy(tagShelfSortMode = mode) }
    }

    fun addLocalFolderUri(uri: String) {
        update { s ->
            if (uri in s.localFolderUris) s else s.copy(localFolderUris = s.localFolderUris + uri)
        }
    }

    fun removeLocalFolderUri(uri: String) {
        update { s -> s.copy(localFolderUris = s.localFolderUris.filterNot { it == uri }) }
    }

    fun hideBookOnPhone(book: Audiobook) {
        update { s ->
            val filtered = s.hiddenBooks.filterNot {
                (book.id.isNotBlank() && it.id == book.id) ||
                    (book.webdavKey.isNotBlank() && it.webdavKey == book.webdavKey)
            }
            s.copy(
                hiddenBooks = listOf(
                    HiddenPhoneBook(
                        id = book.id,
                        webdavKey = book.webdavKey,
                        title = book.title,
                        authors = book.authors,
                    )
                ) + filtered
            )
        }
    }

    fun restoreHiddenBook(entry: HiddenPhoneBook) {
        update { s ->
            s.copy(
                hiddenBooks = s.hiddenBooks.filterNot {
                    (entry.id.isNotBlank() && it.id == entry.id) ||
                        (entry.webdavKey.isNotBlank() && it.webdavKey == entry.webdavKey)
                }
            )
        }
    }

    fun restoreAllHiddenBooks() {
        update { s -> s.copy(hiddenBooks = emptyList()) }
    }
}
