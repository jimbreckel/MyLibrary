package com.mylibrary.video.ui

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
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
import androidx.compose.material.icons.rounded.BookmarkAdd
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.CloudDownload
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.DownloadDone
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Forward10
import androidx.compose.material.icons.rounded.Fullscreen
import androidx.compose.material.icons.rounded.FullscreenExit
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PictureAsPdf
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.RadioButtonUnchecked
import androidx.compose.material.icons.rounded.Replay10
import androidx.compose.material.icons.rounded.SkipNext
import androidx.compose.material.icons.rounded.SkipPrevious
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
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import com.mylibrary.video.data.CompanionPdf
import com.mylibrary.video.data.VideoBookmarkPin
import com.mylibrary.video.data.VideoCourseDetail
import com.mylibrary.video.data.VideoLesson
import com.mylibrary.video.data.formatFileSize
import com.mylibrary.video.data.formatHms
import com.mylibrary.video.player.PlayerPlaybackState
import kotlin.math.roundToInt

@Composable
fun PlayerScreen(
    course: VideoCourseDetail?,
    isCourseLoading: Boolean,
    playback: PlayerPlaybackState,
    exoPlayer: ExoPlayer,
    isFullscreen: Boolean,
    onToggleFullscreen: (Boolean) -> Unit,
    onTogglePlayPause: () -> Unit,
    onPrevLesson: () -> Unit,
    onNextLesson: () -> Unit,
    onSeekRelativeMs: (Long) -> Unit,
    onSetSpeed: (Float) -> Unit,
    onSelectLesson: (Int) -> Unit,
    onToggleLessonCompleted: (Int) -> Unit,
    onSaveBookmarkPin: (label: String, note: String, editingPinId: String?) -> Unit,
    onDeleteBookmarkPin: (String) -> Unit,
    onJumpToBookmarkPin: (VideoBookmarkPin) -> Unit,
    onDownloadSingleLesson: (Int) -> Unit,
    onDeleteOfflineLesson: (Int, String) -> Unit,
    onDownloadFullCourse: (String) -> Unit,
    onOpenCompanionPdf: (Context, CompanionPdf) -> Unit,
    onBrowseCourses: () -> Unit,
) {
    val context = LocalContext.current
    var activeSubTab by remember { mutableIntStateOf(0) } // 0 = Lessons, 1 = Bookmarks, 2 = PDFs & Info
    var showBookmarkDialog by remember { mutableStateOf(false) }
    var editingPin by remember { mutableStateOf<VideoBookmarkPin?>(null) }

    if (isCourseLoading) {
        Box(Modifier.fillMaxSize().background(Slate950), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                CircularProgressIndicator(color = Sky400)
                Spacer(Modifier.height(10.dp))
                Text("Loading video course & synced bookmarks…", color = Sky300, fontSize = 13.sp)
            }
        }
        return
    }

    if (course == null) {
        Box(Modifier.fillMaxSize().background(Slate950), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.padding(24.dp)) {
                Text("No video course open yet", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 17.sp)
                Spacer(Modifier.height(6.dp))
                Text("Select a video course from the Courses or Downloads tab.", color = Slate400, fontSize = 13.sp)
                Spacer(Modifier.height(14.dp))
                Button(onClick = onBrowseCourses, colors = ButtonDefaults.buttonColors(containerColor = Sky400)) {
                    Text("Browse Video Courses", color = Slate950, fontWeight = FontWeight.Bold)
                }
            }
        }
        return
    }

    val activeLesson = course.lessons.getOrNull(playback.activeLessonIndex)

    if (isFullscreen) {
        Box(modifier = Modifier.fillMaxSize().background(Color.Black)) {
            AndroidView(
                factory = { ctx ->
                    PlayerView(ctx).apply {
                        player = exoPlayer
                        useController = true
                        keepScreenOn = true
                    }
                },
                update = { pv -> pv.player = exoPlayer },
                modifier = Modifier.fillMaxSize(),
            )
            IconButton(
                onClick = { onToggleFullscreen(false) },
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(12.dp)
                    .background(Color(0x99000000), RoundedCornerShape(8.dp)),
            ) {
                Icon(Icons.Rounded.FullscreenExit, contentDescription = "Exit Fullscreen", tint = Color.White)
            }
        }
        return
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Slate950),
    ) {
        // 16:9 Embedded Media3 Video Surface
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(16f / 9f)
                .background(Color.Black),
        ) {
            AndroidView(
                factory = { ctx ->
                    PlayerView(ctx).apply {
                        player = exoPlayer
                        useController = true
                        keepScreenOn = true
                    }
                },
                update = { pv -> pv.player = exoPlayer },
                modifier = Modifier.fillMaxSize(),
            )
            IconButton(
                onClick = { onToggleFullscreen(true) },
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(6.dp)
                    .background(Color(0x88000000), RoundedCornerShape(8.dp))
                    .size(34.dp),
            ) {
                Icon(Icons.Rounded.Fullscreen, contentDescription = "Landscape Fullscreen", tint = Color.White)
            }
        }

        // Course & Active Lesson Header
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
            Text(
                text = course.title,
                fontSize = 13.sp,
                fontWeight = FontWeight.Bold,
                color = Sky300,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = "${activeLesson?.sectionTitle?.let { "$it › " } ?: ""}${activeLesson?.title ?: "Lesson ${playback.activeLessonIndex + 1}"}",
                fontSize = 14.sp,
                fontWeight = FontWeight.ExtraBold,
                color = Color.White,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }

        // Transport Controls Row (Explicit Play button + Seek + Prev/Next)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp),
            horizontalArrangement = Arrangement.SpaceEvenly,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = onPrevLesson) {
                Icon(Icons.Rounded.SkipPrevious, contentDescription = "Previous Lesson", tint = Color.White)
            }
            IconButton(onClick = { onSeekRelativeMs(-15_000L) }) {
                Icon(Icons.Rounded.Replay10, contentDescription = "Rewind 15s", tint = Color.White)
            }
            Button(
                onClick = onTogglePlayPause,
                colors = ButtonDefaults.buttonColors(containerColor = Sky400),
                contentPadding = PaddingValues(horizontal = 20.dp, vertical = 8.dp),
            ) {
                Icon(
                    imageVector = if (playback.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                    contentDescription = if (playback.isPlaying) "Pause" else "Play",
                    tint = Slate950,
                )
                Spacer(Modifier.width(4.dp))
                Text(
                    text = if (playback.isPlaying) "Pause" else "Play",
                    color = Slate950,
                    fontWeight = FontWeight.ExtraBold,
                )
            }
            IconButton(onClick = { onSeekRelativeMs(15_000L) }) {
                Icon(Icons.Rounded.Forward10, contentDescription = "Forward 15s", tint = Color.White)
            }
            IconButton(onClick = onNextLesson) {
                Icon(Icons.Rounded.SkipNext, contentDescription = "Next Lesson", tint = Color.White)
            }
        }

        // Action Chips Row: + Bookmark & Note | Mark Completed | Speed | Full Offline Download
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 12.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            AssistChip(
                onClick = {
                    editingPin = null
                    showBookmarkDialog = true
                },
                leadingIcon = {
                    Icon(Icons.Rounded.BookmarkAdd, contentDescription = null, tint = Amber400, modifier = Modifier.size(17.dp))
                },
                label = { Text("+ Bookmark (${formatHms(playback.positionMs / 1000.0)})", fontSize = 12.sp) },
            )

            val isDone = activeLesson?.isCompleted == true
            FilterChip(
                selected = isDone,
                onClick = { onToggleLessonCompleted(playback.activeLessonIndex) },
                leadingIcon = {
                    Icon(
                        imageVector = if (isDone) Icons.Rounded.CheckCircle else Icons.Rounded.RadioButtonUnchecked,
                        contentDescription = null,
                        tint = if (isDone) Emerald400 else Slate400,
                        modifier = Modifier.size(16.dp),
                    )
                },
                label = { Text(if (isDone) "Completed" else "Mark Done", fontSize = 12.sp) },
            )

            val speeds = listOf(0.75f, 1.0f, 1.25f, 1.5f, 1.75f, 2.0f, 2.5f)
            val nextSpeed = speeds[(speeds.indexOfFirst { kotlin.math.abs(it - playback.playbackSpeed) < 0.05f } + 1) % speeds.size]
            AssistChip(
                onClick = { onSetSpeed(nextSpeed) },
                label = { Text("Speed ${playback.playbackSpeed}x", fontSize = 12.sp) },
            )

            AssistChip(
                onClick = { onDownloadFullCourse(course.itemId) },
                leadingIcon = { Icon(Icons.Rounded.CloudDownload, contentDescription = null, tint = Sky300, modifier = Modifier.size(16.dp)) },
                label = { Text("Offline All", fontSize = 12.sp) },
            )
        }

        // Sub-Tabs: Lessons | Bookmarks & Notes | PDFs & Info
        val bmCount = course.bookmarkState.bookmarks.size
        val compCount = course.bookmarkState.completedLessons.size
        TabRow(
            selectedTabIndex = activeSubTab,
            containerColor = Slate900,
            contentColor = Sky400,
        ) {
            Tab(
                selected = activeSubTab == 0,
                onClick = { activeSubTab = 0 },
                text = { Text("Lessons ($compCount/${course.lessons.size})", fontSize = 12.sp, fontWeight = FontWeight.Bold) },
            )
            Tab(
                selected = activeSubTab == 1,
                onClick = { activeSubTab = 1 },
                text = { Text("Bookmarks ($bmCount)", fontSize = 12.sp, fontWeight = FontWeight.Bold) },
            )
            Tab(
                selected = activeSubTab == 2,
                onClick = { activeSubTab = 2 },
                text = { Text("PDFs (${course.companionPdfs.size})", fontSize = 12.sp, fontWeight = FontWeight.Bold) },
            )
        }

        when (activeSubTab) {
            0 -> LessonsPlaylistPane(
                lessons = course.lessons,
                activeLessonIndex = playback.activeLessonIndex,
                onSelectLesson = onSelectLesson,
                onToggleCompleted = onToggleLessonCompleted,
                onDownloadLesson = onDownloadSingleLesson,
                onDeleteOfflineLesson = onDeleteOfflineLesson,
            )

            1 -> BookmarksAndNotesPane(
                pins = course.bookmarkState.bookmarks,
                onJump = onJumpToBookmarkPin,
                onEdit = { pin ->
                    editingPin = pin
                    showBookmarkDialog = true
                },
                onDelete = onDeleteBookmarkPin,
            )

            2 -> CompanionPdfsAndInfoPane(
                course = course,
                onOpenPdf = { pdf -> onOpenCompanionPdf(context, pdf) },
            )
        }
    }

    if (showBookmarkDialog) {
        BookmarkNoteDialog(
            initialLabel = editingPin?.label ?: "",
            initialNote = editingPin?.note ?: "",
            timestampText = editingPin?.let { "L${it.lessonNumber} • ${it.formattedPosition}" }
                ?: "L${playback.activeLessonIndex + 1} • ${formatHms(playback.positionMs / 1000.0)}",
            isEditing = editingPin != null,
            onDismiss = {
                showBookmarkDialog = false
                editingPin = null
            },
            onConfirm = { lbl, note ->
                onSaveBookmarkPin(lbl, note, editingPin?.id)
                showBookmarkDialog = false
                editingPin = null
                activeSubTab = 1
            },
        )
    }
}

@Composable
private fun LessonsPlaylistPane(
    lessons: List<VideoLesson>,
    activeLessonIndex: Int,
    onSelectLesson: (Int) -> Unit,
    onToggleCompleted: (Int) -> Unit,
    onDownloadLesson: (Int) -> Unit,
    onDeleteOfflineLesson: (Int, String) -> Unit,
) {
    val rows = remember(lessons) {
        buildList<Any> {
            var lastSec = ""
            lessons.forEach { l ->
                if (l.sectionTitle != lastSec) {
                    lastSec = l.sectionTitle
                    add(lastSec)
                }
                add(l)
            }
        }
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        items(rows) { item ->
            if (item is String) {
                Text(
                    text = item.uppercase(),
                    color = Sky300,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.ExtraBold,
                    modifier = Modifier.padding(top = 6.dp, bottom = 2.dp, start = 4.dp),
                )
            } else if (item is VideoLesson) {
                val isActive = item.index == activeLessonIndex
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onSelectLesson(item.index) },
                    colors = CardDefaults.cardColors(
                        containerColor = if (isActive) Color(0xFF0C4A6E) else Slate900
                    ),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 8.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        IconButton(
                            onClick = { onToggleCompleted(item.index) },
                            modifier = Modifier.size(32.dp),
                        ) {
                            Icon(
                                imageVector = if (item.isCompleted) Icons.Rounded.CheckCircle else Icons.Rounded.RadioButtonUnchecked,
                                contentDescription = "Completed",
                                tint = if (item.isCompleted) Emerald400 else Slate400,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                        Column(modifier = Modifier.weight(1f).padding(horizontal = 4.dp)) {
                            Text(
                                text = item.title,
                                color = Color.White,
                                fontSize = 13.sp,
                                fontWeight = if (isActive) FontWeight.ExtraBold else FontWeight.SemiBold,
                            )
                            val metaBits = buildList {
                                if (item.formattedDuration.isNotBlank()) add(item.formattedDuration)
                                if (item.sizeBytes > 0L) add(formatFileSize(item.sizeBytes))
                                if (item.isOffline) add("✓ Offline")
                            }
                            if (metaBits.isNotEmpty()) {
                                Text(metaBits.joinToString(" • "), fontSize = 11.sp, color = if (item.isOffline) Emerald400 else Slate400)
                            }
                        }
                        if (item.isOffline) {
                            IconButton(
                                onClick = { onDeleteOfflineLesson(item.index, item.fileName) },
                                modifier = Modifier.size(32.dp),
                            ) {
                                Icon(Icons.Rounded.DownloadDone, contentDescription = "Offline (tap to delete local copy)", tint = Emerald400, modifier = Modifier.size(19.dp))
                            }
                        } else {
                            IconButton(
                                onClick = { onDownloadLesson(item.index) },
                                modifier = Modifier.size(32.dp),
                            ) {
                                Icon(Icons.Rounded.CloudDownload, contentDescription = "Download lesson offline", tint = Sky300, modifier = Modifier.size(19.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BookmarksAndNotesPane(
    pins: List<VideoBookmarkPin>,
    onJump: (VideoBookmarkPin) -> Unit,
    onEdit: (VideoBookmarkPin) -> Unit,
    onDelete: (String) -> Unit,
) {
    if (pins.isEmpty()) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text(
                "No timestamp bookmarks saved yet.\nTap '+ Bookmark' above to save moments & notes synced with the web player.",
                color = Slate400,
                fontSize = 12.sp,
                modifier = Modifier.padding(24.dp),
            )
        }
        return
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(10.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(pins, key = { it.id }) { pin ->
            Card(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onJump(pin) },
                colors = CardDefaults.cardColors(containerColor = Slate900),
                shape = RoundedCornerShape(10.dp),
            ) {
                Column(modifier = Modifier.padding(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = "▶ L${pin.lessonNumber} • ${pin.formattedPosition.ifBlank { formatHms(pin.positionSec) }}",
                            color = Sky400,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.ExtraBold,
                        )
                        Row {
                            IconButton(onClick = { onEdit(pin) }, modifier = Modifier.size(28.dp)) {
                                Icon(Icons.Rounded.Edit, contentDescription = "Edit", tint = Sky300, modifier = Modifier.size(16.dp))
                            }
                            IconButton(onClick = { onDelete(pin.id) }, modifier = Modifier.size(28.dp)) {
                                Icon(Icons.Rounded.Delete, contentDescription = "Delete", tint = Rose400, modifier = Modifier.size(16.dp))
                            }
                        }
                    }
                    Text(pin.label, color = Color.White, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    if (pin.lessonTitle.isNotBlank()) {
                        Text(pin.lessonTitle, color = Slate400, fontSize = 11.sp)
                    }
                    if (pin.note.isNotBlank()) {
                        Spacer(Modifier.height(4.dp))
                        Text(pin.note, color = Color(0xFFE2E8F0), fontSize = 12.sp)
                    }
                }
            }
        }
    }
}

@Composable
private fun CompanionPdfsAndInfoPane(
    course: VideoCourseDetail,
    onOpenPdf: (CompanionPdf) -> Unit,
) {
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (course.companionPdfs.isNotEmpty()) {
            item {
                Text("COMPANION PDFS & GUIDES", color = Sky300, fontSize = 11.sp, fontWeight = FontWeight.ExtraBold)
            }
            items(course.companionPdfs, key = { it.index }) { pdf ->
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onOpenPdf(pdf) },
                    colors = CardDefaults.cardColors(containerColor = Slate900),
                ) {
                    Row(
                        modifier = Modifier.padding(10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Rounded.PictureAsPdf, contentDescription = null, tint = Rose400)
                        Spacer(Modifier.width(10.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Text(pdf.fileName, color = Color.White, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                            Text(
                                "${formatFileSize(pdf.size)}${if (pdf.localFilePath != null) " • Downloaded" else " • Tap to download & open"}",
                                color = Slate400,
                                fontSize = 11.sp,
                            )
                        }
                    }
                }
            }
        }

        item {
            Spacer(Modifier.height(4.dp))
            Text("COURSE OVERVIEW", color = Sky300, fontSize = 11.sp, fontWeight = FontWeight.ExtraBold)
            Spacer(Modifier.height(4.dp))
            Text(
                text = course.description.ifBlank { "No additional overview text for this video course." },
                color = Color(0xFFCBD5E1),
                fontSize = 12.sp,
            )
        }
    }
}

@Composable
private fun BookmarkNoteDialog(
    initialLabel: String,
    initialNote: String,
    timestampText: String,
    isEditing: Boolean,
    onDismiss: () -> Unit,
    onConfirm: (String, String) -> Unit,
) {
    var label by remember { mutableStateOf(initialLabel) }
    var note by remember { mutableStateOf(initialNote) }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (isEditing) "Edit Bookmark ($timestampText)" else "Bookmark $timestampText") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = label,
                    onValueChange = { label = it },
                    label = { Text("Title / Topic") },
                    placeholder = { Text("e.g. Architecture Diagram, Important CLI command") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = note,
                    onValueChange = { note = it },
                    label = { Text("Optional Note") },
                    placeholder = { Text("Notes sync two-way with the MyLibrary Web Video Player…") },
                    minLines = 3,
                    maxLines = 6,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            Button(
                onClick = { onConfirm(label, note) },
                colors = ButtonDefaults.buttonColors(containerColor = Sky400),
            ) {
                Text("Save Bookmark", color = Slate950, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        },
    )
}
