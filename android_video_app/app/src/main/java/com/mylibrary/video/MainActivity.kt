package com.mylibrary.video

import android.app.Activity
import android.content.pm.ActivityInfo
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CloudDownload
import androidx.compose.material.icons.rounded.OndemandVideo
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.VideoLibrary
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.mylibrary.video.data.formatFileSize
import com.mylibrary.video.data.formatHms
import com.mylibrary.video.ui.CoursesScreen
import com.mylibrary.video.ui.DownloadsScreen
import com.mylibrary.video.ui.Emerald400
import com.mylibrary.video.ui.MyLibraryVideoTheme
import com.mylibrary.video.ui.PlayerScreen
import com.mylibrary.video.ui.SettingsScreen
import com.mylibrary.video.ui.Sky300
import com.mylibrary.video.ui.Sky400
import com.mylibrary.video.ui.Slate400
import com.mylibrary.video.ui.Slate800
import com.mylibrary.video.ui.Slate900
import com.mylibrary.video.ui.Slate950
import com.mylibrary.video.ui.VideoNavTab
import com.mylibrary.video.ui.VideoViewModel

class MainActivity : ComponentActivity() {
    private val viewModel: VideoViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MyLibraryVideoTheme {
                MyLibraryVideoRoot(viewModel = viewModel)
            }
        }
    }

    override fun onStop() {
        viewModel.playerController.persistNow(completed = false)
        super.onStop()
    }
}

@Composable
private fun MyLibraryVideoRoot(viewModel: VideoViewModel) {
    val ui by viewModel.ui.collectAsState()
    val settings by viewModel.settings.collectAsState()
    val playback by viewModel.playbackState.collectAsState()
    val activeDownloads by viewModel.activeDownloads.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }
    val activity = LocalContext.current as? Activity

    // Toggle Landscape + Immersive system bars on Fullscreen toggle
    LaunchedEffect(ui.isFullscreen) {
        val act = activity ?: return@LaunchedEffect
        val controller = WindowCompat.getInsetsController(act.window, act.window.decorView)
        if (ui.isFullscreen) {
            act.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            controller.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            act.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            controller.show(WindowInsetsCompat.Type.systemBars())
        }
    }

    BackHandler(enabled = ui.isFullscreen) {
        viewModel.setFullscreen(false)
    }

    LaunchedEffect(ui.toastMessage) {
        val msg = ui.toastMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            viewModel.clearToast()
        }
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            if (!ui.isFullscreen) {
                Column {
                    // Persistent MiniPlayerBar when a course is open on non-Player tabs
                    val curCourse = ui.currentCourse
                    if (curCourse != null && ui.activeTab != VideoNavTab.PLAYER) {
                        val activeLesson = curCourse.lessons.getOrNull(playback.activeLessonIndex)
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .background(Slate800)
                                .clickable { viewModel.selectTab(VideoNavTab.PLAYER) }
                                .padding(horizontal = 12.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = curCourse.title,
                                    color = Color.White,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    text = "L${playback.activeLessonIndex + 1}: ${activeLesson?.title ?: ""} • ${formatHms(playback.positionMs / 1000.0)}",
                                    color = Sky300,
                                    fontSize = 11.sp,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            IconButton(onClick = { viewModel.playerController.togglePlayPause() }) {
                                Icon(
                                    imageVector = if (playback.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                                    contentDescription = "Play/Pause",
                                    tint = Sky400,
                                )
                            }
                        }
                    }

                    NavigationBar(containerColor = Slate900) {
                        NavigationBarItem(
                            selected = ui.activeTab == VideoNavTab.COURSES,
                            onClick = { viewModel.selectTab(VideoNavTab.COURSES) },
                            icon = { Icon(Icons.Rounded.VideoLibrary, contentDescription = "Courses") },
                            label = { Text("Courses") },
                        )
                        NavigationBarItem(
                            selected = ui.activeTab == VideoNavTab.PLAYER,
                            onClick = { viewModel.selectTab(VideoNavTab.PLAYER) },
                            icon = { Icon(Icons.Rounded.OndemandVideo, contentDescription = "Player") },
                            label = { Text("Player") },
                        )
                        NavigationBarItem(
                            selected = ui.activeTab == VideoNavTab.DOWNLOADS,
                            onClick = { viewModel.selectTab(VideoNavTab.DOWNLOADS) },
                            icon = {
                                BadgedBox(
                                    badge = {
                                        if (activeDownloads.isNotEmpty()) {
                                            Badge { Text("${activeDownloads.size}") }
                                        }
                                    }
                                ) {
                                    Icon(Icons.Rounded.CloudDownload, contentDescription = "Downloads")
                                }
                            },
                            label = { Text("Offline") },
                        )
                        NavigationBarItem(
                            selected = ui.activeTab == VideoNavTab.SETTINGS,
                            onClick = { viewModel.selectTab(VideoNavTab.SETTINGS) },
                            icon = {
                                BadgedBox(
                                    badge = {
                                        if (ui.updateInfo?.isNewerThanInstalled == true) {
                                            Badge { Text("!") }
                                        }
                                    }
                                ) {
                                    Icon(Icons.Rounded.Settings, contentDescription = "Settings")
                                }
                            },
                            label = { Text("Settings") },
                        )
                    }
                }
            }
        }
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(if (ui.isFullscreen) androidx.compose.foundation.layout.PaddingValues() else innerPadding),
        ) {
            when (ui.activeTab) {
                VideoNavTab.COURSES -> CoursesScreen(
                    ui = ui,
                    activeDownloads = activeDownloads,
                    onSearchChange = viewModel::setSearchQuery,
                    onFilterSelect = viewModel::setFilter,
                    onTagSelect = viewModel::setTagFilter,
                    onSortSelect = viewModel::setSortMode,
                    onRefresh = { viewModel.refreshCatalog(forceRefresh = false) },
                    onSyncNasVideos = viewModel::syncNasVideosOnServer,
                    onOpenCourse = { id -> viewModel.openCourse(id, switchToPlayerTab = true) },
                    onToggleInteresting = viewModel::toggleCourseInteresting,
                    onDownloadCourse = viewModel::downloadFullCourse,
                    onRemoveFromPhone = viewModel::removeCourseFromThisPhone,
                )

                VideoNavTab.PLAYER -> PlayerScreen(
                    course = ui.currentCourse,
                    isCourseLoading = ui.isCourseLoading,
                    playback = playback,
                    exoPlayer = viewModel.playerController.exoPlayer,
                    isFullscreen = ui.isFullscreen,
                    onToggleFullscreen = viewModel::setFullscreen,
                    onTogglePlayPause = viewModel.playerController::togglePlayPause,
                    onPrevLesson = viewModel::prevLesson,
                    onNextLesson = viewModel::nextLesson,
                    onSeekRelativeMs = viewModel.playerController::seekRelativeMs,
                    onSetSpeed = viewModel.playerController::setPlaybackSpeed,
                    onSelectLesson = { idx -> viewModel.jumpToLesson(idx, startSec = 0.0, autoPlay = false) },
                    onToggleLessonCompleted = viewModel::toggleLessonCompleted,
                    onSaveBookmarkPin = viewModel::saveBookmarkPin,
                    onDeleteBookmarkPin = viewModel::deleteBookmarkPin,
                    onJumpToBookmarkPin = viewModel::jumpToBookmarkPin,
                    onDownloadSingleLesson = viewModel::downloadSingleLesson,
                    onDeleteOfflineLesson = viewModel::deleteOfflineLesson,
                    onDownloadFullCourse = viewModel::downloadFullCourse,
                    onOpenCompanionPdf = viewModel::openCompanionPdf,
                    onBrowseCourses = { viewModel.selectTab(VideoNavTab.COURSES) },
                )

                VideoNavTab.DOWNLOADS -> DownloadsScreen(
                    offlineCourses = ui.offlineCourses,
                    activeDownloads = activeDownloads,
                    onCancelDownload = viewModel.downloader::cancelDownload,
                    onOpenCourse = { id -> viewModel.openCourse(id, switchToPlayerTab = true) },
                    onDeleteOfflineFiles = viewModel::deleteOfflineCourseFiles,
                )

                VideoNavTab.SETTINGS -> SettingsScreen(
                    settings = settings,
                    ui = ui,
                    onSaveSettings = viewModel.settingsStore::update,
                    onTestAndRefresh = { viewModel.refreshCatalog(forceRefresh = true) },
                    onCheckUpdates = { viewModel.checkForAppUpdate(silent = false) },
                    onInstallUpdate = viewModel::downloadAndInstallUpdate,
                    onRestoreHiddenVideo = viewModel::restoreHiddenVideo,
                    onRestoreAllHiddenVideos = viewModel::restoreAllHiddenVideos,
                )
            }
        }
    }

    // Automatic In-App OTA Update Prompt (matches MyLibrary Audio)
    val upd = ui.updateInfo
    val ctx = LocalContext.current
    if (ui.showUpdateDialog && upd != null && upd.isNewerThanInstalled) {
        AlertDialog(
            onDismissRequest = { if (!ui.isDownloadingUpdate) viewModel.dismissUpdateDialog() },
            containerColor = Slate900,
            titleContentColor = Color.White,
            textContentColor = Color(0xFFCBD5E1),
            title = { Text("Update Available: v${upd.versionName}") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = upd.notes.ifBlank {
                            "A newer MyLibrary Video build (v${upd.versionName}, build ${upd.versionCode}) is available on your NAS."
                        },
                        fontSize = 13.sp,
                    )
                    if (upd.sizeBytes > 0L) {
                        Text(
                            text = "Size: ${formatFileSize(upd.sizeBytes)}${if (upd.builtAt.isNotBlank()) " • Built ${upd.builtAt}" else ""}",
                            color = Slate400,
                            fontSize = 12.sp,
                        )
                    }
                    val prog = ui.updateDownloadProgress
                    if (prog != null) {
                        LinearProgressIndicator(
                            progress = { prog },
                            modifier = Modifier.fillMaxWidth(),
                            color = Sky400,
                        )
                        Text("Downloading APK… ${(prog * 100f).toInt()}%", color = Sky300, fontSize = 12.sp)
                    }
                }
            },
            confirmButton = {
                Button(
                    enabled = !ui.isDownloadingUpdate,
                    onClick = { viewModel.downloadAndInstallUpdate(ctx) },
                    colors = ButtonDefaults.buttonColors(containerColor = Emerald400),
                ) {
                    Text(
                        text = if (ui.isDownloadingUpdate) "Downloading…" else "Download & Install",
                        color = Slate950,
                        fontWeight = FontWeight.Bold,
                    )
                }
            },
            dismissButton = {
                if (!ui.isDownloadingUpdate) {
                    TextButton(onClick = { viewModel.dismissUpdateDialog() }) {
                        Text("Later", color = Sky300)
                    }
                }
            },
        )
    }
}
