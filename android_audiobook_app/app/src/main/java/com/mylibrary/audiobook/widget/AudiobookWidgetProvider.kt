package com.mylibrary.audiobook.widget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews
import com.mylibrary.audiobook.MainActivity
import com.mylibrary.audiobook.MyLibraryAudioApp
import com.mylibrary.audiobook.R
import com.mylibrary.audiobook.data.formatHms
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Home Screen Mini-Player Widget: displays the active or most recent audiobook,
 * chapter progress, and instant -15s / Play-Pause / +30s controls.
 */
class AudiobookWidgetProvider : AppWidgetProvider() {

    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        for (id in appWidgetIds) {
            appWidgetManager.updateAppWidget(id, buildRemoteViews(context))
        }
    }

    override fun onReceive(context: Context, intent: Intent) {
        super.onReceive(context, intent)
        val app = context.applicationContext as? MyLibraryAudioApp ?: return
        when (intent.action) {
            ACTION_PLAY_PAUSE -> {
                val ctrl = app.playerController
                if (ctrl.state.value.currentBook != null) {
                    ctrl.togglePlayPause()
                } else {
                    // Cold-start resume: find most recent downloaded/local book, or launch app
                    val pending = goAsync()
                    CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
                        try {
                            val curSettings = app.settingsStore.current
                            val localBms = app.bookmarkRepository.loadAllLocal()
                            val candidates = (app.downloader.listDownloadedBooks(localBms) +
                                app.localScanner.scanLocalDownloads(localBms))
                                .filterNot { curSettings.isBookHidden(it) }
                            val recent = candidates.maxByOrNull { it.bookmarkState?.updatedEpoch ?: 0.0 }
                            if (recent != null && recent.chapters.isNotEmpty()) {
                                ctrl.openAudiobook(recent, autoPlay = true)
                            } else {
                                val openIntent = Intent(context, MainActivity::class.java).apply {
                                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                                    putExtra(MainActivity.EXTRA_OPEN_NOW_PLAYING, true)
                                }
                                context.startActivity(openIntent)
                            }
                        } finally {
                            pending.finish()
                        }
                    }
                }
            }
            ACTION_REWIND_15 -> {
                app.playerController.seekRelative(-15)
            }
            ACTION_FORWARD_30 -> {
                app.playerController.seekRelative(30)
            }
        }
    }

    companion object {
        const val ACTION_PLAY_PAUSE = "com.mylibrary.audiobook.widget.ACTION_PLAY_PAUSE"
        const val ACTION_REWIND_15 = "com.mylibrary.audiobook.widget.ACTION_REWIND_15"
        const val ACTION_FORWARD_30 = "com.mylibrary.audiobook.widget.ACTION_FORWARD_30"
        private const val PREFS_NAME = "mylibrary_widget_state"

        fun saveSnapshotAndRefresh(
            context: Context,
            title: String,
            chapterLine: String,
            positionSec: Double,
            chapterDurSec: Double,
            overallPct: Double,
            isPlaying: Boolean,
            sleepTag: String = "",
        ) {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            prefs.edit()
                .putString("title", title)
                .putString("chapter", chapterLine)
                .putFloat("pos_sec", positionSec.toFloat())
                .putFloat("dur_sec", chapterDurSec.toFloat())
                .putFloat("pct", overallPct.toFloat())
                .putBoolean("playing", isPlaying)
                .putString("sleep", sleepTag)
                .apply()
            requestUpdate(context)
        }

        fun requestUpdate(context: Context) {
            val mgr = AppWidgetManager.getInstance(context)
            val ids = mgr.getAppWidgetIds(ComponentName(context, AudiobookWidgetProvider::class.java))
            if (ids.isEmpty()) return
            val views = buildRemoteViews(context)
            for (id in ids) {
                mgr.updateAppWidget(id, views)
            }
        }

        private fun buildRemoteViews(context: Context): RemoteViews {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            val title = prefs.getString("title", "MyLibrary Audio").orEmpty().ifBlank { "MyLibrary Audio" }
            val chapter = prefs.getString("chapter", "Tap to resume listening").orEmpty().ifBlank { "Tap to resume listening" }
            val posSec = prefs.getFloat("pos_sec", 0f).toDouble()
            val durSec = prefs.getFloat("dur_sec", 0f).toDouble()
            val pct = prefs.getFloat("pct", 0f).toDouble()
            val isPlaying = prefs.getBoolean("playing", false)
            val sleep = prefs.getString("sleep", "").orEmpty()

            val timeLine = buildString {
                append(formatHms(posSec))
                if (durSec > 0.0) append(" / ${formatHms(durSec)}")
                append(" • ${String.format("%.1f%%", pct)}")
                if (sleep.isNotBlank()) append(" • $sleep")
            }

            return RemoteViews(context.packageName, R.layout.widget_audiobook_player).apply {
                setTextViewText(R.id.widget_book_title, title)
                setTextViewText(R.id.widget_chapter_info, chapter)
                setTextViewText(R.id.widget_time_info, timeLine)
                setTextViewText(R.id.widget_btn_play, if (isPlaying) "⏸" else "▶")
                setProgressBar(R.id.widget_progress, 1000, (pct * 10.0).toInt().coerceIn(0, 1000), false)

                val openAppIntent = Intent(context, MainActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                    putExtra(MainActivity.EXTRA_OPEN_NOW_PLAYING, true)
                }
                val openPi = PendingIntent.getActivity(
                    context,
                    100,
                    openAppIntent,
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                )
                setOnClickPendingIntent(R.id.widget_info_area, openPi)

                setOnClickPendingIntent(R.id.widget_btn_rew, actionPendingIntent(context, ACTION_REWIND_15, 101))
                setOnClickPendingIntent(R.id.widget_btn_play, actionPendingIntent(context, ACTION_PLAY_PAUSE, 102))
                setOnClickPendingIntent(R.id.widget_btn_fwd, actionPendingIntent(context, ACTION_FORWARD_30, 103))
            }
        }

        private fun actionPendingIntent(context: Context, action: String, reqCode: Int): PendingIntent {
            val intent = Intent(context, AudiobookWidgetProvider::class.java).apply {
                this.action = action
            }
            return PendingIntent.getBroadcast(
                context,
                reqCode,
                intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
        }
    }
}
