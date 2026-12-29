package com.mylibrary.video.data

import kotlin.math.roundToInt

data class HiddenPhoneVideo(
    val id: String,
    val webdavKey: String,
    val title: String,
    val authors: String = "",
)

data class VideoCourseSummary(
    val id: String,
    val webdavKey: String,
    val title: String,
    val authors: String = "Unknown Author",
    val publisher: String = "",
    val isbn: String = "",
    val coverUrl: String = "",
    val filePath: String = "",
    val containerKind: String = "zip",
    val totalSize: Long = 0L,
    val totalDurationSec: Double = 0.0,
    val formattedDuration: String = "",
    val sectionsCount: Int = 1,
    val lessonsCount: Int = 1,
    val companionPdfsCount: Int = 0,
    val descriptionSnippet: String = "",
    val isInteresting: Boolean = false,
    val tags: List<String> = emptyList(),
    val progressPct: Double = 0.0,
    val lessonIndex: Int = 0,
    val lessonTitle: String = "",
    val positionSec: Double = 0.0,
    val completedLessonsCount: Int = 0,
    val bookmarksCount: Int = 0,
    val updatedEpoch: Double = 0.0,
    val offlineLessonsCount: Int = 0,
) {
    val isAllOffline: Boolean
        get() = lessonsCount > 0 && offlineLessonsCount >= lessonsCount
}

data class VideoLesson(
    val index: Int,
    val number: Int,
    val title: String,
    val sectionIndex: Int = 1,
    val sectionTitle: String = "Course Lessons",
    val summary: String = "",
    val fileName: String = "",
    val sizeBytes: Long = 0L,
    val durationSec: Double = 0.0,
    val formattedDuration: String = "",
    val streamUrl: String = "",
    val localFilePath: String? = null,
    val isCompleted: Boolean = false,
) {
    val isOffline: Boolean
        get() = !localFilePath.isNullOrBlank()
}

data class CompanionPdf(
    val index: Int,
    val fileName: String,
    val size: Long = 0L,
    val pdfUrl: String = "",
    val localFilePath: String? = null,
)

data class VideoBookmarkPin(
    val id: String,
    val lessonIndex: Int,
    val lessonNumber: Int,
    val lessonTitle: String = "",
    val sectionTitle: String = "",
    val positionSec: Double,
    val formattedPosition: String = "",
    val label: String,
    val note: String = "",
    val createdAt: String = "",
    val createdEpoch: Double = 0.0,
)

data class VideoBookmarkState(
    val itemId: String,
    val webdavKey: String,
    val title: String = "",
    val filePath: String = "",
    val lessonIndex: Int = 0,
    val lessonTitle: String = "",
    val sectionTitle: String = "",
    val positionSec: Double = 0.0,
    val lessonDurationSec: Double = 0.0,
    val lessonsCount: Int = 1,
    val completedLessons: List<Int> = emptyList(),
    val progressPct: Double = 0.0,
    val playbackRate: Float = 1.0f,
    val bookmarks: List<VideoBookmarkPin> = emptyList(),
    val deletedPinIds: List<String> = emptyList(),
    val updatedEpoch: Double = 0.0,
    val dirtyForSync: Boolean = false,
)

data class VideoCourseDetail(
    val itemId: String,
    val webdavKey: String,
    val title: String,
    val authors: String,
    val publisher: String,
    val isbn: String,
    val coverUrl: String,
    val filePath: String,
    val containerKind: String,
    val isInteresting: Boolean,
    val tags: List<String>,
    val description: String,
    val totalSize: Long,
    val totalDurationSec: Double,
    val formattedDuration: String,
    val sectionsCount: Int,
    val lessonsCount: Int,
    val lessons: List<VideoLesson>,
    val companionPdfs: List<CompanionPdf>,
    val bookmarkState: VideoBookmarkState,
)

data class ShelfTagCount(
    val name: String,
    val count: Int,
)

data class VideoShelvesSummary(
    val totalCount: Int = 0,
    val inProgressCount: Int = 0,
    val completedCount: Int = 0,
    val interestingCount: Int = 0,
    val tags: List<ShelfTagCount> = emptyList(),
)

data class CourseDownloadProgress(
    val courseId: String,
    val courseTitle: String,
    val currentLessonNumber: Int,
    val totalLessons: Int,
    val bytesDownloaded: Long = 0L,
    val totalBytes: Long = 0L,
    val statusText: String = "Downloading…",
)

fun formatHms(seconds: Double): String {
    val total = seconds.coerceAtLeast(0.0).roundToInt()
    val h = total / 3600
    val m = (total % 3600) / 60
    val s = total % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
}

fun formatFileSize(bytes: Long): String {
    if (bytes <= 0L) return "0 MB"
    val mb = bytes.toDouble() / (1024.0 * 1024.0)
    return if (mb >= 1024.0) "%.2f GB".format(mb / 1024.0) else "%.1f MB".format(mb)
}
