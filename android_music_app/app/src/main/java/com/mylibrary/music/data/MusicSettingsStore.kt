package com.mylibrary.music.data

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

data class MusicSettings(
    val lanServerUrl: String = "http://192.168.1.43:8080/mylibrary",
    val externalServerUrl: String = "",
    val serverUsername: String = "",
    val serverPassword: String = "",
    val webDavEnabled: Boolean = true,
    val webDavLanUrl: String = "http://192.168.1.43:5005",
    val webDavExternalUrl: String = "",
    val webDavSubpath: String = "common/webdav/Apps/Music",
    val webDavUsername: String = "jmbreckel",
    val webDavPassword: String = "",
)

class MusicSettingsStore(context: Context) {
    private val prefs = context.getSharedPreferences("mylibrary_music_prefs", Context.MODE_PRIVATE)

    private val _flow = MutableStateFlow(load())
    val flow: StateFlow<MusicSettings> = _flow.asStateFlow()

    val current: MusicSettings
        get() = _flow.value

    private fun load(): MusicSettings = MusicSettings(
        lanServerUrl = prefs.getString("lan_url", "http://192.168.1.43:8080/mylibrary").orEmpty().trimEnd('/'),
        externalServerUrl = prefs.getString("ext_url", "").orEmpty().trimEnd('/'),
        serverUsername = prefs.getString("srv_user", "").orEmpty(),
        serverPassword = prefs.getString("srv_pass", "").orEmpty(),
        webDavEnabled = prefs.getBoolean("dav_enabled", true),
        webDavLanUrl = prefs.getString("dav_lan", "http://192.168.1.43:5005").orEmpty().trimEnd('/'),
        webDavExternalUrl = prefs.getString("dav_ext", "").orEmpty().trimEnd('/'),
        webDavSubpath = prefs.getString("dav_sub", "common/webdav/Apps/Music").orEmpty().trim('/'),
        webDavUsername = prefs.getString("dav_user", "jmbreckel").orEmpty(),
        webDavPassword = prefs.getString("dav_pass", "").orEmpty(),
    )

    fun save(updated: MusicSettings) {
        val clean = updated.copy(
            lanServerUrl = updated.lanServerUrl.trim().trimEnd('/'),
            externalServerUrl = updated.externalServerUrl.trim().trimEnd('/'),
            webDavLanUrl = updated.webDavLanUrl.trim().trimEnd('/'),
            webDavExternalUrl = updated.webDavExternalUrl.trim().trimEnd('/'),
            webDavSubpath = updated.webDavSubpath.trim().trim('/'),
        )
        prefs.edit()
            .putString("lan_url", clean.lanServerUrl)
            .putString("ext_url", clean.externalServerUrl)
            .putString("srv_user", clean.serverUsername)
            .putString("srv_pass", clean.serverPassword)
            .putBoolean("dav_enabled", clean.webDavEnabled)
            .putString("dav_lan", clean.webDavLanUrl)
            .putString("dav_ext", clean.webDavExternalUrl)
            .putString("dav_sub", clean.webDavSubpath)
            .putString("dav_user", clean.webDavUsername)
            .putString("dav_pass", clean.webDavPassword)
            .apply()
        _flow.value = clean
    }
}
