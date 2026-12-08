package com.mylibrary.audiobook.data

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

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
    val volumeBoostDb: Int = 0,
    val skipSilence: Boolean = false,
    val bluetoothSkipSeeksInsteadOfChapter: Boolean = true,
    val autoSyncOnReconnect: Boolean = true,
    val autoCheckUpdates: Boolean = true,
    val autoSyncWebDav: Boolean = true,
    val localFolderUris: List<String> = emptyList(),
)

class SettingsStore(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("mylibrary_audio_settings", Context.MODE_PRIVATE)

    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<AppSettings> = _settings.asStateFlow()

    val current: AppSettings get() = _settings.value

    private fun load(): AppSettings {
        val rawFolders = prefs.getStringSet("local_folder_uris", emptySet())?.toList()?.sorted() ?: emptyList()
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
            volumeBoostDb = prefs.getInt("volume_boost_db", 0).coerceIn(0, 12),
            skipSilence = prefs.getBoolean("skip_silence", false),
            bluetoothSkipSeeksInsteadOfChapter = prefs.getBoolean("bt_skip_seeks", true),
            autoSyncOnReconnect = prefs.getBoolean("auto_sync_on_reconnect", true),
            autoCheckUpdates = prefs.getBoolean("auto_check_updates", true),
            autoSyncWebDav = prefs.getBoolean("auto_sync_webdav", true),
            localFolderUris = rawFolders,
        )
    }

    fun update(transform: (AppSettings) -> AppSettings) {
        val next = transform(_settings.value)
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
            .putInt("volume_boost_db", next.volumeBoostDb.coerceIn(0, 12))
            .putBoolean("skip_silence", next.skipSilence)
            .putBoolean("bt_skip_seeks", next.bluetoothSkipSeeksInsteadOfChapter)
            .putBoolean("auto_sync_on_reconnect", next.autoSyncOnReconnect)
            .putBoolean("auto_check_updates", next.autoCheckUpdates)
            .putBoolean("auto_sync_webdav", next.autoSyncWebDav)
            .putStringSet("local_folder_uris", next.localFolderUris.toSet())
            .apply()
        _settings.value = load()
    }

    fun addLocalFolderUri(uri: String) {
        update { s ->
            if (uri in s.localFolderUris) s else s.copy(localFolderUris = s.localFolderUris + uri)
        }
    }

    fun removeLocalFolderUri(uri: String) {
        update { s -> s.copy(localFolderUris = s.localFolderUris.filterNot { it == uri }) }
    }
}
