package com.mylibrary.video.player

import android.content.Context
import android.net.Uri
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import com.mylibrary.video.data.VideoApiClient
import com.mylibrary.video.data.VideoCourseDetail
import com.mylibrary.video.data.VideoLesson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File

data class PlayerPlaybackState(
    val isPlaying: Boolean = false,
    val isBuffering: Boolean = false,
    val positionMs: Long = 0L,
    val durationMs: Long = 0L,
    val playbackSpeed: Float = 1.0f,
    val activeLessonIndex: Int = 0,
)

/**
 * Media3 ExoPlayer video controller for `MyLibrary Video`.
 * Never auto-plays unless the user explicitly presses a Play button (except natural lesson
 * auto-advance when an actively playing lesson finishes and `onLessonEnded` fires).
 */
class VideoPlayerController(
    context: Context,
    apiClient: VideoApiClient,
    private val onProgressPersist: (lessonIndex: Int, posSec: Double, durSec: Double, speed: Float, completed: Boolean) -> Unit,
    private val onAutoAdvanceRequested: (nextLessonIndex: Int) -> Unit,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var tickerJob: Job? = null
    private var lastAutoPersistMs: Long = 0L
    private var currentCourse: VideoCourseDetail? = null

    val exoPlayer: ExoPlayer = run {
        val okFactory = OkHttpDataSource.Factory(apiClient.httpClient)
        val dsFactory = DefaultDataSource.Factory(context, okFactory)
        ExoPlayer.Builder(context)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dsFactory))
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE)
                    .build(),
                true,
            )
            .setHandleAudioBecomingNoisy(true)
            .build()
    }

    private val _state = MutableStateFlow(PlayerPlaybackState())
    val state: StateFlow<PlayerPlaybackState> = _state.asStateFlow()

    init {
        exoPlayer.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                refreshState()
                if (isPlaying) {
                    startTicker()
                } else {
                    stopTicker()
                    persistNow(completed = false)
                }
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                refreshState()
                if (playbackState == Player.STATE_ENDED) {
                    val wasPlaying = exoPlayer.playWhenReady
                    exoPlayer.playWhenReady = false
                    persistNow(completed = true)
                    val course = currentCourse
                    val curIdx = _state.value.activeLessonIndex
                    if (wasPlaying && course != null && curIdx + 1 < course.lessons.size) {
                        onAutoAdvanceRequested(curIdx + 1)
                    }
                }
            }
        })
    }

    fun loadCourseLesson(
        course: VideoCourseDetail,
        lessonIndex: Int,
        startPositionSec: Double,
        playbackSpeed: Float,
        autoPlay: Boolean = false,
    ) {
        currentCourse = course
        if (course.lessons.isEmpty()) return
        val safeIdx = lessonIndex.coerceIn(0, course.lessons.lastIndex)
        val lesson: VideoLesson = course.lessons[safeIdx]

        val uri = if (!lesson.localFilePath.isNullOrBlank() && File(lesson.localFilePath).exists()) {
            Uri.fromFile(File(lesson.localFilePath))
        } else {
            Uri.parse(lesson.streamUrl)
        }

        val item = MediaItem.Builder()
            .setUri(uri)
            .setMediaId("${course.itemId}:$safeIdx")
            .setMediaMetadata(
                MediaMetadata.Builder()
                    .setTitle(lesson.title)
                    .setArtist(course.authors)
                    .setAlbumTitle(course.title)
                    .build()
            )
            .build()

        val startMs = (startPositionSec.coerceAtLeast(0.0) * 1000.0).toLong()
        val spd = playbackSpeed.coerceIn(0.5f, 3.0f)

        exoPlayer.playWhenReady = autoPlay
        exoPlayer.setMediaItem(item, startMs)
        exoPlayer.playbackParameters = PlaybackParameters(spd)
        exoPlayer.prepare()
        if (!autoPlay) {
            exoPlayer.pause()
        }

        _state.value = _state.value.copy(
            activeLessonIndex = safeIdx,
            positionMs = startMs,
            playbackSpeed = spd,
            isPlaying = autoPlay,
        )
    }

    fun togglePlayPause() {
        if (exoPlayer.isPlaying) {
            exoPlayer.pause()
        } else {
            if (exoPlayer.playbackState == Player.STATE_ENDED) {
                exoPlayer.seekTo(0L)
            }
            exoPlayer.playWhenReady = true
            exoPlayer.play()
        }
    }

    fun pause() {
        if (exoPlayer.isPlaying || exoPlayer.playWhenReady) {
            exoPlayer.playWhenReady = false
            exoPlayer.pause()
        }
    }

    fun seekRelativeMs(deltaMs: Long) {
        val dur = exoPlayer.duration.takeIf { it > 0L } ?: Long.MAX_VALUE
        val target = (exoPlayer.currentPosition + deltaMs).coerceIn(0L, dur)
        exoPlayer.seekTo(target)
        refreshState()
        persistNow(completed = false)
    }

    fun seekToMs(posMs: Long) {
        val dur = exoPlayer.duration.takeIf { it > 0L } ?: Long.MAX_VALUE
        exoPlayer.seekTo(posMs.coerceIn(0L, dur))
        refreshState()
        persistNow(completed = false)
    }

    fun setPlaybackSpeed(speed: Float) {
        val spd = speed.coerceIn(0.5f, 3.0f)
        exoPlayer.playbackParameters = PlaybackParameters(spd)
        _state.value = _state.value.copy(playbackSpeed = spd)
        persistNow(completed = false)
    }

    fun closeIfMatching(courseId: String) {
        if (currentCourse?.itemId == courseId) {
            pause()
            exoPlayer.clearMediaItems()
            currentCourse = null
            _state.value = PlayerPlaybackState()
        }
    }

    fun persistNow(completed: Boolean = false) {
        val course = currentCourse ?: return
        if (course.lessons.isEmpty()) return
        val idx = _state.value.activeLessonIndex.coerceIn(0, course.lessons.lastIndex)
        val posSec = exoPlayer.currentPosition.coerceAtLeast(0L).toDouble() / 1000.0
        val durSec = exoPlayer.duration.takeIf { it > 0L }?.let { it.toDouble() / 1000.0 }
            ?: course.lessons[idx].durationSec
        onProgressPersist(idx, posSec, durSec, _state.value.playbackSpeed, completed)
    }

    private fun refreshState() {
        _state.value = _state.value.copy(
            isPlaying = exoPlayer.isPlaying,
            isBuffering = exoPlayer.playbackState == Player.STATE_BUFFERING,
            positionMs = exoPlayer.currentPosition.coerceAtLeast(0L),
            durationMs = exoPlayer.duration.takeIf { it > 0L } ?: 0L,
            playbackSpeed = exoPlayer.playbackParameters.speed,
        )
    }

    private fun startTicker() {
        if (tickerJob?.isActive == true) return
        tickerJob = scope.launch {
            while (isActive) {
                refreshState()
                val now = System.currentTimeMillis()
                if (now - lastAutoPersistMs >= 10_000L && exoPlayer.isPlaying) {
                    lastAutoPersistMs = now
                    persistNow(completed = false)
                }
                delay(500L)
            }
        }
    }

    private fun stopTicker() {
        tickerJob?.cancel()
        tickerJob = null
    }

    fun release() {
        persistNow(completed = false)
        stopTicker()
        exoPlayer.release()
    }
}
