package com.mylibrary.video.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Cancel
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.video.data.CourseDownloadProgress
import com.mylibrary.video.data.VideoCourseSummary
import com.mylibrary.video.data.formatFileSize

@Composable
fun DownloadsScreen(
    offlineCourses: List<VideoCourseSummary>,
    activeDownloads: Map<String, CourseDownloadProgress>,
    onCancelDownload: (String) -> Unit,
    onOpenCourse: (String) -> Unit,
    onDeleteOfflineFiles: (String) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Slate950)
            .padding(12.dp),
    ) {
        Text("Offline Video Downloads", color = Color.White, fontWeight = FontWeight.ExtraBold, fontSize = 18.sp)
        val totalBytes = offlineCourses.sumOf { it.totalSize }
        Text(
            "${offlineCourses.size} downloaded course(s) • ${formatFileSize(totalBytes)} on device",
            color = Slate400,
            fontSize = 12.sp,
        )
        Spacer(Modifier.height(10.dp))

        if (activeDownloads.isEmpty() && offlineCourses.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    "No offline video courses downloaded yet.\nTap 'Offline' on any course or '⬇' on individual lessons to watch without Wi-Fi.",
                    color = Slate400,
                    fontSize = 13.sp,
                    modifier = Modifier.padding(20.dp),
                )
            }
            return
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            items(activeDownloads.values.toList(), key = { "active_${it.courseId}" }) { prog ->
                Card(
                    colors = CardDefaults.cardColors(containerColor = Slate900),
                    shape = RoundedCornerShape(12.dp),
                ) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(prog.courseTitle, color = Color.White, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                                Text(prog.statusText, color = Sky300, fontSize = 12.sp)
                            }
                            IconButton(onClick = { onCancelDownload(prog.courseId) }) {
                                Icon(Icons.Rounded.Cancel, contentDescription = "Cancel", tint = Rose400)
                            }
                        }
                        Spacer(Modifier.height(6.dp))
                        LinearProgressIndicator(
                            progress = {
                                if (prog.totalBytes > 0L) {
                                    (prog.bytesDownloaded.toFloat() / prog.totalBytes.toFloat()).coerceIn(0f, 1f)
                                } else if (prog.totalLessons > 0) {
                                    prog.currentLessonNumber.toFloat() / prog.totalLessons.toFloat()
                                } else 0f
                            },
                            modifier = Modifier.fillMaxWidth(),
                            color = Sky400,
                        )
                    }
                }
            }

            items(offlineCourses, key = { it.id }) { course ->
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onOpenCourse(course.id) },
                    colors = CardDefaults.cardColors(containerColor = Slate900),
                    shape = RoundedCornerShape(12.dp),
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(course.title, color = Color.White, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                            Text(course.authors, color = Sky300, fontSize = 12.sp)
                            Spacer(Modifier.height(3.dp))
                            Text(
                                "${course.offlineLessonsCount}/${course.lessonsCount} lessons offline • ${formatFileSize(course.totalSize)}",
                                color = Emerald400,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                            )
                        }
                        IconButton(onClick = { onOpenCourse(course.id) }) {
                            Icon(Icons.Rounded.PlayArrow, contentDescription = "Open", tint = Sky400)
                        }
                        Spacer(Modifier.width(2.dp))
                        IconButton(onClick = { onDeleteOfflineFiles(course.id) }) {
                            Icon(Icons.Rounded.Delete, contentDescription = "Delete offline files", tint = Rose400)
                        }
                    }
                }
            }
        }
    }
}
