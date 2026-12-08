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
) {
    private val connectivityManager =
        context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var lastFlushMs: Long = 0L
    private var registered = false

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            triggerFlush()
        }

        override fun onCapabilitiesChanged(network: Network, networkCapabilities: NetworkCapabilities) {
            if (networkCapabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                triggerFlush()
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

    private fun triggerFlush() {
        val now = System.currentTimeMillis()
        if (now - lastFlushMs < 15_000L) return
        if (!settingsStore.current.autoSyncOnReconnect || !settingsStore.current.webDavEnabled) return
        lastFlushMs = now
        scope.launch {
            runCatching { bookmarkRepository.flushDirtyBookmarksIfNeeded() }
        }
    }
}
