package com.mylibrary.audiobook.data

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Monitors Android network connectivity and automatically flushes locally saved
 * offline (`dirtyForSync`) bookmarks to WebDAV the moment internet/LAN returns.
 */
class NetworkSyncMonitor(
    context: Context,
    private val settingsStore: SettingsStore,
    private val bookmarkRepository: BookmarkRepository,
    private val apiClient: MyLibraryApiClient? = null,
) {
    private val connectivityManager =
        context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var lastFlushMs: Long = 0L
    private var registered = false

    private var lastWifiTransport: Boolean = false

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            apiClient?.resetOfflineCooldown()
            triggerFlush(force = false)
        }

        override fun onCapabilitiesChanged(network: Network, networkCapabilities: NetworkCapabilities) {
            val hasWifi = networkCapabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
            val wifiJustConnected = hasWifi && !lastWifiTransport
            lastWifiTransport = hasWifi
            if (wifiJustConnected) {
                apiClient?.resetOfflineCooldown()
            }
            if (wifiJustConnected || networkCapabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                // Force immediate flush when transitioning from Cellular -> Home LAN Wi-Fi
                triggerFlush(force = wifiJustConnected)
            }
        }
    }

    fun start() {
        val cm = connectivityManager ?: return
        if (registered) return
        runCatching {
            val req = NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .build()
            cm.registerNetworkCallback(req, callback)
            registered = true
        }
    }

    fun triggerFlush(force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (!force && now - lastFlushMs < 10_000L) return
        if (!settingsStore.current.autoSyncOnReconnect) return
        lastFlushMs = now
        scope.launch {
            runCatching { bookmarkRepository.flushDirtyBookmarksIfNeeded() }
        }
    }
}
