package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.DownloadProgress
import com.mylibrary.audiobook.data.ReadToMeJob
import com.mylibrary.audiobook.data.ReadToMeQueueState

/**
 * Compact 1-line live progress hint shown across other app screens (Library, Shelves,
 * Downloads, Settings, and Now Playing) whenever a Read-to-Me conversion or queue is active.
 * Tapping anywhere opens the full Read-to-Me Queue & Progress screen.
 */
@Composable
fun ReadToMeProgressHintBar(
    queueState: ReadToMeJob,
    waitingCount: Int,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val pctFloat = (queueState.progressPct / 100.0).toFloat().coerceIn(0f, 1f)
    Column(
        modifier = modifier
            .fillMaxWidth()
            .background(Color(0xFF14102A))
            .border(width = 1.dp, color = MyLibColors.PurpleLight.copy(alpha = 0.35f))
            .clickable { onClick() },
    ) {
        LinearProgressIndicator(
            progress = { pctFloat.coerceAtLeast(0.03f) },
            modifier = Modifier
                .fillMaxWidth()
                .height(2.5.dp),
            color = MyLibColors.Emerald,
            trackColor = Color(0xFF1E293B),
        )
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(
                imageVector = Icons.Rounded.RecordVoiceOver,
                contentDescription = "Read-to-Me Converting",
                tint = MyLibColors.Emerald,
                modifier = Modifier.size(16.dp),
            )
            Text(
                text = buildString {
                    append("Read-to-Me: ")
                    append(queueState.title)
                },
                color = MyLibColors.TextPrimary,
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            val chText = if (queueState.totalChapters > 0) {
                "${queueState.completedChapters}/${queueState.totalChapters} (${String.format("%.0f%%", queueState.progressPct)})"
            } else {
                queueState.status.replaceFirstChar { it.uppercase() }
            }
            Text(
                text = chText,
                color = MyLibColors.Emerald,
                fontSize = 11.sp,
                fontWeight = FontWeight.ExtraBold,
                fontFamily = FontFamily.Monospace,
            )
            if (waitingCount > 0) {
                Surface(
                    color = Color(0xFFFBBF24).copy(alpha = 0.18f),
                    shape = RoundedCornerShape(999.dp),
                    border = androidx.compose.foundation.BorderStroke(1.dp, Color(0xFFFBBF24).copy(alpha = 0.55f)),
                ) {
                    Text(
                        text = "+$waitingCount",
                        color = Color(0xFFFDE68A),
                        fontSize = 10.sp,
                        fontWeight = FontWeight.ExtraBold,
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp),
                    )
                }
            }
            Icon(
                imageVector = Icons.Rounded.ChevronRight,
                contentDescription = "Open Read-to-Me Queue",
                tint = MyLibColors.SkyLight,
                modifier = Modifier.size(18.dp),
            )
        }
    }
}

@Composable
fun ReadToMeQueueScreen(
    queueState: ReadToMeQueueState,
    activeDownloads: Map<String, DownloadProgress>,
    downloadedBookIds: Set<String>,
    onRefresh: () -> Unit,
    onPlayAudiobookId: (String) -> Unit,
    onDownloadJob: (ReadToMeJob) -> Unit,
    onPrioritizeJob: (Int) -> Unit,
    onCancelJob: (Int) -> Unit,
    onResumeJob: (ReadToMeJob) -> Unit,
) {
    val converting = queueState.currentConverting
    val waiting = queueState.waitingJobs
    val history = queueState.historyJobs

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MyLibColors.BgDeep)
            .padding(horizontal = 16.dp)
            .padding(top = 12.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "Read-to-Me Queue & Progress",
                    color = MyLibColors.TextPrimary,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.ExtraBold,
                )
                Text(
                    text = "Converts 1 book at a time • Auto-starts queued books in order",
                    color = MyLibColors.TextMuted,
                    fontSize = 12.sp,
                )
            }
            IconButton(onClick = onRefresh) {
                if (queueState.isLoading) {
                    CircularProgressIndicator(
                        color = MyLibColors.SkyAccent,
                        strokeWidth = 2.dp,
                        modifier = Modifier.size(20.dp),
                    )
                } else {
                    Icon(
                        imageVector = Icons.Rounded.Refresh,
                        contentDescription = "Refresh Queue",
                        tint = MyLibColors.SkyLight,
                    )
                }
            }
        }

        if (!queueState.error.isNullOrBlank()) {
            Spacer(Modifier.height(8.dp))
            Surface(
                color = MyLibColors.Rose.copy(alpha = 0.14f),
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(
                    text = queueState.error,
                    color = MyLibColors.Rose,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(10.dp),
                )
            }
        }

        Spacer(Modifier.height(10.dp))

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(bottom = 110.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // 1. Active Conversion Card
            item(key = "section_converting") {
                Text(
                    text = "NOW CONVERTING",
                    color = MyLibColors.Emerald,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.ExtraBold,
                )
                Spacer(Modifier.height(6.dp))
                if (converting != null) {
                    val pctFloat = (converting.progressPct / 100.0).toFloat().coerceIn(0f, 1f)
                    val dlProg = activeDownloads[converting.audiobookItemId]
                    val isDl = converting.audiobookItemId.isNotBlank() && converting.audiobookItemId in downloadedBookIds
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(14.dp))
                            .background(
                                Brush.linearGradient(
                                    listOf(Color(0xFF152528), MyLibColors.BgCard)
                                )
                            )
                            .border(1.dp, MyLibColors.Emerald.copy(alpha = 0.55f), RoundedCornerShape(14.dp))
                            .padding(14.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.Top,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = converting.title,
                                    color = MyLibColors.TextPrimary,
                                    fontSize = 16.sp,
                                    fontWeight = FontWeight.ExtraBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                if (converting.authors.isNotBlank()) {
                                    Text(
                                        text = converting.authors,
                                        color = MyLibColors.TextSecondary,
                                        fontSize = 13.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                Text(
                                    text = "Voice: ${converting.voice.removePrefix("en-")} (${converting.rate})",
                                    color = MyLibColors.PurpleSoft,
                                    fontSize = 11.sp,
                                    fontFamily = FontFamily.Monospace,
                                )
                            }
                            Text(
                                text = String.format("%.1f%%", converting.progressPct),
                                color = MyLibColors.Emerald,
                                fontSize = 18.sp,
                                fontWeight = FontWeight.ExtraBold,
                                fontFamily = FontFamily.Monospace,
                            )
                        }

                        LinearProgressIndicator(
                            progress = { pctFloat.coerceAtLeast(0.02f) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(8.dp)
                                .clip(RoundedCornerShape(999.dp)),
                            color = MyLibColors.Emerald,
                            trackColor = Color(0xFF1E293B),
                        )

                        Text(
                            text = "${converting.completedChapters} / ${if (converting.totalChapters > 0) converting.totalChapters else "?"} chapters • ${converting.currentChapterTitle}",
                            color = MyLibColors.SkyLight,
                            fontSize = 12.sp,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )

                        if (dlProg != null) {
                            Text(
                                text = "⬇ Pulling ready chapters to phone: ${dlProg.currentChapter}/${dlProg.totalChapters}...",
                                color = MyLibColors.Emerald,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }

                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            if (converting.audiobookItemId.isNotBlank() && converting.completedChapters > 0) {
                                Button(
                                    onClick = { onPlayAudiobookId(converting.audiobookItemId) },
                                    modifier = Modifier.weight(1f),
                                    shape = RoundedCornerShape(10.dp),
                                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp),
                                    colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.Emerald),
                                ) {
                                    Icon(Icons.Rounded.PlayArrow, contentDescription = null, tint = Color.Black, modifier = Modifier.size(16.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text("Play Ready", color = Color.Black, fontSize = 12.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1)
                                }
                                OutlinedButton(
                                    onClick = { onDownloadJob(converting) },
                                    enabled = dlProg == null,
                                    modifier = Modifier.weight(1.1f),
                                    shape = RoundedCornerShape(10.dp),
                                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp),
                                ) {
                                    Icon(Icons.Rounded.DownloadForOffline, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text(
                                        text = if (isDl) "Pull New Ch." else "Download",
                                        color = MyLibColors.SkyLight,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                    )
                                }
                            }
                            OutlinedButton(
                                onClick = { onCancelJob(converting.id) },
                                shape = RoundedCornerShape(10.dp),
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                            ) {
                                Text("Cancel", color = MyLibColors.Rose, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                } else {
                    Surface(
                        color = MyLibColors.BgCard.copy(alpha = 0.7f),
                        shape = RoundedCornerShape(12.dp),
                        border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.BorderSubtle),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            text = "No active Read-to-Me conversion running right now. Send any ebook to Read-to-Me from the MyLibrary web catalog to start or queue conversions.",
                            color = MyLibColors.TextMuted,
                            fontSize = 13.sp,
                            modifier = Modifier.padding(14.dp),
                        )
                    }
                }
            }

            // 2. Waiting Queue Section
            item(key = "section_waiting_hdr") {
                Text(
                    text = "UP NEXT IN QUEUE (${waiting.size})",
                    color = Color(0xFFFBBF24),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.ExtraBold,
                )
            }
            if (waiting.isEmpty()) {
                item(key = "section_waiting_empty") {
                    Text(
                        text = "Queue is empty — any additional books sent to Read-to-Me will wait here and start automatically.",
                        color = MyLibColors.TextMuted,
                        fontSize = 12.sp,
                    )
                }
            } else {
                itemsIndexed(waiting, key = { _, j -> "wait_${j.id}" }) { idx, job ->
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(MyLibColors.BgCard)
                            .border(1.dp, Color(0xFFFBBF24).copy(alpha = 0.35f), RoundedCornerShape(12.dp))
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Surface(
                            color = Color(0xFFFBBF24).copy(alpha = 0.2f),
                            shape = RoundedCornerShape(999.dp),
                        ) {
                            Text(
                                text = "#${idx + 1}",
                                color = Color(0xFFFDE68A),
                                fontSize = 11.sp,
                                fontWeight = FontWeight.ExtraBold,
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                            )
                        }
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = job.title,
                                color = MyLibColors.TextPrimary,
                                fontSize = 14.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                text = "${job.authors.ifBlank { "Unknown Author" }} • ${job.voice.removePrefix("en-")}",
                                color = MyLibColors.TextMuted,
                                fontSize = 11.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        if (idx > 0) {
                            TextButton(
                                onClick = { onPrioritizeJob(job.id) },
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                            ) {
                                Text("↑ Next", color = MyLibColors.SkyLight, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        IconButton(
                            onClick = { onCancelJob(job.id) },
                            modifier = Modifier.size(30.dp),
                        ) {
                            Icon(Icons.Rounded.Close, contentDescription = "Remove from queue", tint = MyLibColors.Rose, modifier = Modifier.size(18.dp))
                        }
                    }
                }
            }

            // 3. Recent & Completed Conversions
            if (history.isNotEmpty()) {
                item(key = "section_history_hdr") {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "RECENT CONVERSIONS (${history.size})",
                        color = MyLibColors.TextSecondary,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.ExtraBold,
                    )
                }
                items(history, key = { "hist_${it.id}" }) { job ->
                    val isDone = job.status == "completed"
                    val isDl = job.audiobookItemId.isNotBlank() && job.audiobookItemId in downloadedBookIds
                    val dlProg = activeDownloads[job.audiobookItemId]
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(MyLibColors.BgCard.copy(alpha = 0.8f))
                            .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(12.dp))
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = job.title,
                                color = MyLibColors.TextPrimary,
                                fontSize = 14.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            val stLine = when (job.status) {
                                "completed" -> "✓ Completed (${job.completedChapters}/${job.totalChapters} ch) • ${job.updatedAt}"
                                "failed" -> "⚠ Failed: ${job.errorMessage.ifBlank { "Error" }}"
                                else -> "Cancelled (${job.completedChapters}/${job.totalChapters} ch) • ${job.updatedAt}"
                            }
                            Text(
                                text = stLine,
                                color = when (job.status) {
                                    "completed" -> MyLibColors.Emerald
                                    "failed" -> MyLibColors.Rose
                                    else -> Color(0xFFFBBF24)
                                },
                                fontSize = 11.sp,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        if (isDone && job.audiobookItemId.isNotBlank()) {
                            IconButton(
                                onClick = { onDownloadJob(job) },
                                enabled = dlProg == null,
                                modifier = Modifier.size(34.dp),
                            ) {
                                Icon(
                                    imageVector = if (isDl) Icons.Rounded.DownloadDone else Icons.Rounded.DownloadForOffline,
                                    contentDescription = if (isDl) "Re-download chapters" else "Download offline",
                                    tint = if (isDl) MyLibColors.Emerald else MyLibColors.SkyAccent,
                                )
                            }
                            IconButton(
                                onClick = { onPlayAudiobookId(job.audiobookItemId) },
                                modifier = Modifier.size(34.dp),
                            ) {
                                Icon(
                                    imageVector = Icons.Rounded.PlayCircle,
                                    contentDescription = "Play audiobook",
                                    tint = MyLibColors.Emerald,
                                    modifier = Modifier.size(26.dp),
                                )
                            }
                        } else if (job.bookItemId.isNotBlank()) {
                            TextButton(
                                onClick = { onResumeJob(job) },
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                            ) {
                                Text("↻ Queue", color = MyLibColors.PurpleSoft, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                }
            }
        }
    }
}
