package com.mylibrary.video.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Bookmark
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Clear
import androidx.compose.material.icons.rounded.CloudDownload
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.DownloadDone
import androidx.compose.material.icons.rounded.Movie
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material.icons.rounded.Star
import androidx.compose.material.icons.rounded.StarBorder
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import com.mylibrary.video.data.CourseDownloadProgress
import com.mylibrary.video.data.VideoCourseSummary
import com.mylibrary.video.data.formatFileSize
import com.mylibrary.video.data.formatHms
import kotlin.math.roundToInt

@Composable
fun CoursesScreen(
    ui: VideoUiState,
    activeDownloads: Map<String, CourseDownloadProgress>,
    onSearchChange: (String) -> Unit,
    onFilterSelect: (String) -> Unit,
    onTagSelect: (String) -> Unit,
    onSortSelect: (String) -> Unit,
    onRefresh: () -> Unit,
    onSyncNasVideos: () -> Unit,
    onOpenCourse: (String) -> Unit,
    onToggleInteresting: (String) -> Unit,
    onDownloadCourse: (String) -> Unit,
    onRemoveFromPhone: (VideoCourseSummary) -> Unit,
) {
    var pendingRemoveCourse by remember { mutableStateOf<VideoCourseSummary?>(null) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Slate950)
            .padding(horizontal = 12.dp, vertical = 8.dp),
    ) {
        // Header Row
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Rounded.Movie, contentDescription = null, tint = Sky400, modifier = Modifier.size(24.dp))
                Spacer(Modifier.width(8.dp))
                Column {
                    Text("MyLibrary Video", fontWeight = FontWeight.ExtraBold, fontSize = 18.sp, color = Color.White)
                    Text(
                        "${ui.courses.size} video course(s) • Two-way bookmark sync",
                        fontSize = 11.sp,
                        color = Slate400,
                    )
                }
            }
            Row {
                IconButton(onClick = onSyncNasVideos) {
                    Icon(Icons.Rounded.Sync, contentDescription = "Scan NAS /videos", tint = Emerald400)
                }
                IconButton(onClick = onRefresh) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Refresh", tint = Sky300)
                }
            }
        }

        Spacer(Modifier.height(6.dp))

        // Search Box
        OutlinedTextField(
            value = ui.searchQuery,
            onValueChange = onSearchChange,
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            placeholder = { Text("Search video courses, authors, ISBN, topics…", fontSize = 13.sp) },
            leadingIcon = { Icon(Icons.Rounded.Search, contentDescription = null, tint = Sky400) },
            trailingIcon = {
                if (ui.searchQuery.isNotEmpty()) {
                    IconButton(onClick = { onSearchChange("") }) {
                        Icon(Icons.Rounded.Clear, contentDescription = "Clear")
                    }
                }
            },
            shape = RoundedCornerShape(12.dp),
        )

        Spacer(Modifier.height(8.dp))

        // Filter & Sort Chips
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            FilterChip(
                selected = ui.activeFilter == "all",
                onClick = { onFilterSelect("all") },
                label = { Text("All (${ui.shelves.totalCount.coerceAtLeast(ui.courses.size)})", fontSize = 12.sp) },
            )
            FilterChip(
                selected = ui.activeFilter == "in_progress",
                onClick = { onFilterSelect("in_progress") },
                label = { Text("▶ In Progress (${ui.shelves.inProgressCount})", fontSize = 12.sp) },
            )
            FilterChip(
                selected = ui.activeFilter == "completed",
                onClick = { onFilterSelect("completed") },
                label = { Text("✓ Completed (${ui.shelves.completedCount})", fontSize = 12.sp) },
            )
            FilterChip(
                selected = ui.activeFilter == "interesting",
                onClick = { onFilterSelect("interesting") },
                label = { Text("★ Interesting (${ui.shelves.interestingCount})", fontSize = 12.sp) },
            )
            FilterChip(
                selected = ui.activeFilter == "offline",
                onClick = { onFilterSelect("offline") },
                label = { Text("⬇ Offline (${ui.offlineCourses.size})", fontSize = 12.sp) },
            )
            val nextSort = when (ui.sortMode) {
                "recent" -> "title"
                "title" -> "author"
                "author" -> "lessons"
                else -> "recent"
            }
            AssistChip(
                onClick = { onSortSelect(nextSort) },
                label = { Text("Sort: ${ui.sortMode.replaceFirstChar { it.uppercase() }}", fontSize = 12.sp) },
            )
        }

        // Dynamic Topic Tags Row
        if (ui.shelves.tags.isNotEmpty()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                ui.shelves.tags.take(10).forEach { tag ->
                    FilterChip(
                        selected = ui.activeTag == tag.name,
                        onClick = { onTagSelect(tag.name) },
                        label = { Text("${tag.name} (${tag.count})", fontSize = 11.sp) },
                    )
                }
            }
        }

        if (!ui.errorMessage.isNullOrBlank()) {
            Text(
                text = ui.errorMessage,
                color = Amber400,
                fontSize = 12.sp,
                modifier = Modifier.padding(vertical = 4.dp),
            )
        }

        if (ui.isLoading) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = Sky400)
            }
        } else if (ui.courses.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("No matching video courses found.", color = Slate400)
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(vertical = 6.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(ui.courses, key = { it.id }) { course ->
                    VideoCourseCard(
                        course = course,
                        dlProgress = activeDownloads[course.id],
                        onOpen = { onOpenCourse(course.id) },
                        onToggleInteresting = { onToggleInteresting(course.id) },
                        onDownload = { onDownloadCourse(course.id) },
                        onRemoveFromPhone = { pendingRemoveCourse = course },
                    )
                }
            }
        }
    }

    pendingRemoveCourse?.let { target ->
        AlertDialog(
            onDismissRequest = { pendingRemoveCourse = null },
            title = { Text("Remove from This Phone?") },
            text = {
                Text(
                    "\"${target.title}\" will be hidden on this phone and any downloaded offline video files on this phone will be removed.\n\n" +
                        "Your MyLibrary server files and synced bookmarks remain completely untouched, and you can restore it anytime in Settings."
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        onRemoveFromPhone(target)
                        pendingRemoveCourse = null
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = Rose400),
                ) {
                    Text("Remove from Phone", color = Slate950, fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingRemoveCourse = null }) {
                    Text("Cancel")
                }
            },
        )
    }
}

@Composable
private fun VideoCourseCard(
    course: VideoCourseSummary,
    dlProgress: CourseDownloadProgress?,
    onOpen: () -> Unit,
    onToggleInteresting: () -> Unit,
    onDownload: () -> Unit,
    onRemoveFromPhone: () -> Unit,
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onOpen() },
        colors = CardDefaults.cardColors(containerColor = Slate900),
        shape = RoundedCornerShape(14.dp),
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Box(
                    modifier = Modifier
                        .size(width = 72.dp, height = 94.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .background(Slate800),
                    contentAlignment = Alignment.Center,
                ) {
                    if (course.coverUrl.isNotBlank()) {
                        AsyncImage(
                            model = course.coverUrl,
                            contentDescription = course.title,
                            modifier = Modifier.fillMaxSize(),
                            contentScale = ContentScale.Crop,
                        )
                    } else {
                        Icon(Icons.Rounded.Movie, contentDescription = null, tint = Sky400, modifier = Modifier.size(32.dp))
                    }
                }

                Spacer(Modifier.width(12.dp))

                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = course.title,
                        fontWeight = FontWeight.Bold,
                        fontSize = 15.sp,
                        color = Color.White,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = course.authors,
                        fontSize = 12.sp,
                        color = Sky300,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "${course.sectionsCount} sec • ${course.lessonsCount} lessons • ${formatFileSize(course.totalSize)}" +
                            if (course.companionPdfsCount > 0) " • ${course.companionPdfsCount} PDF(s)" else "",
                        fontSize = 11.sp,
                        color = Slate400,
                    )

                    if (course.offlineLessonsCount > 0) {
                        Spacer(Modifier.height(3.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Rounded.DownloadDone, contentDescription = null, tint = Emerald400, modifier = Modifier.size(14.dp))
                            Spacer(Modifier.width(4.dp))
                            Text(
                                text = "${course.offlineLessonsCount}/${course.lessonsCount} offline",
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                                color = Emerald400,
                            )
                        }
                    }

                    if (course.bookmarksCount > 0) {
                        Spacer(Modifier.height(2.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Rounded.Bookmark, contentDescription = null, tint = Amber400, modifier = Modifier.size(13.dp))
                            Spacer(Modifier.width(4.dp))
                            Text(
                                text = "${course.bookmarksCount} bookmark note(s)",
                                fontSize = 11.sp,
                                color = Amber400,
                            )
                        }
                    }
                }

                Column(horizontalAlignment = Alignment.End) {
                    IconButton(onClick = onToggleInteresting, modifier = Modifier.size(32.dp)) {
                        Icon(
                            imageVector = if (course.isInteresting) Icons.Rounded.Star else Icons.Rounded.StarBorder,
                            contentDescription = "Interesting",
                            tint = if (course.isInteresting) Amber400 else Slate400,
                        )
                    }
                    IconButton(onClick = onRemoveFromPhone, modifier = Modifier.size(32.dp)) {
                        Icon(
                            imageVector = Icons.Rounded.DeleteOutline,
                            contentDescription = "Remove from This Phone",
                            tint = Slate400,
                        )
                    }
                }
            }

            if (dlProgress != null) {
                Spacer(Modifier.height(8.dp))
                Text(dlProgress.statusText, fontSize = 11.sp, color = Sky300)
                Spacer(Modifier.height(3.dp))
                LinearProgressIndicator(
                    progress = {
                        if (dlProgress.totalLessons > 0) {
                            dlProgress.currentLessonNumber.toFloat() / dlProgress.totalLessons.toFloat()
                        } else 0f
                    },
                    modifier = Modifier.fillMaxWidth(),
                    color = Sky400,
                )
            } else if (course.progressPct > 0.0 || course.positionSec > 3.0) {
                Spacer(Modifier.height(8.dp))
                LinearProgressIndicator(
                    progress = { (course.progressPct.toFloat() / 100f).coerceIn(0.02f, 1f) },
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(5.dp)
                        .clip(RoundedCornerShape(99.dp)),
                    color = if (course.progressPct >= 99.5) Emerald400 else Sky400,
                    trackColor = Slate800,
                )
            }

            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Button(
                    onClick = onOpen,
                    colors = ButtonDefaults.buttonColors(containerColor = Sky400),
                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
                ) {
                    Icon(
                        imageVector = if (course.progressPct >= 99.5) Icons.Rounded.CheckCircle else Icons.Rounded.PlayArrow,
                        contentDescription = null,
                        tint = Slate950,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(5.dp))
                    val btnLabel = if (course.progressPct > 0.0 || course.positionSec > 3.0) {
                        "Resume L${course.lessonIndex + 1} • ${formatHms(course.positionSec)} (${course.progressPct.roundToInt()}%)"
                    } else {
                        "Open Course"
                    }
                    Text(btnLabel, color = Slate950, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                }

                if (!course.isAllOffline && dlProgress == null) {
                    TextButton(onClick = onDownload) {
                        Icon(Icons.Rounded.CloudDownload, contentDescription = null, tint = Sky300, modifier = Modifier.size(17.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("Offline", color = Sky300, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                    }
                }
            }
        }
    }
}
