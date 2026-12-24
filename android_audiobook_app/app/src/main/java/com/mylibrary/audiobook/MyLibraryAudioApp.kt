package com.mylibrary.audiobook

import android.app.Application
import com.mylibrary.audiobook.data.AppUpdater
import com.mylibrary.audiobook.data.AudiobookDownloader
import com.mylibrary.audiobook.data.BookmarkRepository
import com.mylibrary.audiobook.data.LocalDownloadsScanner
import com.mylibrary.audiobook.data.MyLibraryApiClient
import com.mylibrary.audiobook.data.NetworkSyncMonitor
import com.mylibrary.audiobook.data.SettingsStore
import com.mylibrary.audiobook.data.WebDavBookmarkClient
import com.mylibrary.audiobook.player.AudiobookPlayerController

class MyLibraryAudioApp : Application() {
    lateinit var settingsStore: SettingsStore
        private set
    lateinit var apiClient: MyLibraryApiClient
        private set
    lateinit var webDavClient: WebDavBookmarkClient
        private set
    lateinit var bookmarkRepository: BookmarkRepository
        private set
    lateinit var downloader: AudiobookDownloader
        private set
    lateinit var localScanner: LocalDownloadsScanner
        private set
    lateinit var playerController: AudiobookPlayerController
        private set
    lateinit var appUpdater: AppUpdater
        private set
    lateinit var networkSyncMonitor: NetworkSyncMonitor
        private set

    override fun onCreate() {
        super.onCreate()
        settingsStore = SettingsStore(this)
        apiClient = MyLibraryApiClient(settingsStore, context = this)
        webDavClient = WebDavBookmarkClient(settingsStore)
        bookmarkRepository = BookmarkRepository(this, settingsStore, webDavClient, apiClient)
        downloader = AudiobookDownloader(this, apiClient)
        localScanner = LocalDownloadsScanner(this, settingsStore)
        playerController = AudiobookPlayerController(
            context = this,
            settingsStore = settingsStore,
            bookmarkRepository = bookmarkRepository,
            apiClient = apiClient,
            downloader = downloader,
            offlineBookLookup = { bookId ->
                downloader.listDownloadedBooks(bookmarkRepository.loadAllLocal())
                    .firstOrNull { it.id == bookId }
            },
        )
        appUpdater = AppUpdater(this, settingsStore, apiClient)
        networkSyncMonitor = NetworkSyncMonitor(this, settingsStore, bookmarkRepository, apiClient)
        networkSyncMonitor.start()
    }
}
