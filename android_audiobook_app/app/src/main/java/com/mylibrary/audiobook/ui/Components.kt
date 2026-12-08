package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.VolumeUp
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import com.mylibrary.audiobook.data.*
import com.mylibrary.audiobook.player.PlayerUiState

@Composable
fun AudiobookCover(
    coverUrl: String?,
    title: String,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(10.dp))
            .background(
                Brush.linearGradient(
                    listOf(Color(0xFF3B0764), Color(0xFF0C4A6E))
                )
            )
            .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(10.dp)),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            imageVector = Icons.Rounded.Headphones,
            contentDescription = title,
            tint = MyLibColors.PurpleLight.copy(alpha = 0.65f),
            modifier = Modifier.size(30.dp),
        )
        if (!coverUrl.isNullOrBlank()) {
            AsyncImage(
                model = coverUrl,
                contentDescription = title,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}

@Composable
fun MiniPlayerBar(
    playerState: PlayerUiState,
    onExpand: () -> Unit,
    onTogglePlay: () -> Unit,
    onRewind15: () -> Unit,
    onForward30: () -> Unit,
) {
    val book = playerState.currentBook ?: return
    val progress = (playerState.overallProgressPct / 100.0).toFloat().coerceIn(0f, 1f)

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(MyLibColors.BgSurface.copy(alpha = 0.98f))
            .border(width = 1.dp, color = MyLibColors.PurpleLight.copy(alpha = 0.45f))
            .clickable { onExpand() }
    ) {
        LinearProgressIndicator(
            progress = { progress },
            modifier = Modifier
                .fillMaxWidth()
                .height(2.5.dp),
            color = MyLibColors.PurpleLight,
            trackColor = Color(0xFF1E293B),
        )
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            AudiobookCover(
                coverUrl = book.coverUrl,
                title = book.title,
                modifier = Modifier.size(46.dp),
            )
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = book.title,
                    color = MyLibColors.TextPrimary,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = "Ch.${playerState.chapterIndex + 1}: ${playerState.chapterTitle}",
                    color = MyLibColors.SkyAccent,
                    fontSize = 12.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = "${formatHms(playerState.positionSec)} / ${formatHms(playerState.chapterDurationSec)} • ${String.format("%.1f%%", playerState.overallProgressPct)}",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                    if (playerState.sleepTimer.mode == SleepTimerMode.MINUTES) {
                        Text(
                            text = "💤 ${formatHms(playerState.sleepTimer.remainingSec.toDouble())}",
                            color = MyLibColors.PurpleSoft,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    } else if (playerState.sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) {
                        Text(
                            text = "💤 End Ch.",
                            color = MyLibColors.SkyLight,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
            IconButton(onClick = onRewind15, modifier = Modifier.size(36.dp)) {
                Icon(Icons.Rounded.Replay10, contentDescription = "-15s", tint = MyLibColors.TextSecondary)
            }
            Box(
                modifier = Modifier
                    .size(40.dp)
                    .clip(CircleShape)
                    .background(Brush.linearGradient(listOf(MyLibColors.PurplePrimary, MyLibColors.SkyAccent)))
                    .clickable { onTogglePlay() },
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = if (playerState.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                    contentDescription = "Play/Pause",
                    tint = Color.White,
                )
            }
            IconButton(onClick = onForward30, modifier = Modifier.size(36.dp)) {
                Icon(Icons.Rounded.Forward30, contentDescription = "+30s", tint = MyLibColors.TextSecondary)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SleepTimerSheet(
    sleepTimer: SleepTimerState,
    shakeEnabled: Boolean,
    shakeExtendMinutes: Int,
    onToggleShake: (Boolean) -> Unit,
    onDismiss: () -> Unit,
    onSetMinutes: (Int) -> Unit,
    onSetEndOfChapter: () -> Unit,
    onExtend10m: () -> Unit,
    onCancelTimer: () -> Unit,
) {
    var customMinsText by remember(sleepTimer.startedMinutes) {
        mutableStateOf(sleepTimer.startedMinutes.toString())
    }
    val presets = listOf(15, 30, 45, 60, 90)

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        contentColor = MyLibColors.TextPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Icon(Icons.Rounded.Bedtime, contentDescription = null, tint = MyLibColors.PurpleLight)
                    Text("Sleep Timer — Play for X Minutes", fontWeight = FontWeight.Bold, fontSize = 16.sp, color = MyLibColors.PurpleSoft)
                }
                if (sleepTimer.mode != SleepTimerMode.OFF) {
                    val pillText = if (sleepTimer.mode == SleepTimerMode.END_OF_CHAPTER) "End of Ch."
                    else formatHms(sleepTimer.remainingSec.toDouble())
                    Surface(
                        color = MyLibColors.PurplePrimary.copy(alpha = 0.25f),
                        shape = RoundedCornerShape(999.dp),
                    ) {
                        Text(
                            text = "💤 $pillText",
                            color = MyLibColors.PurpleSoft,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                        )
                    }
                }
            }

            Text(
                text = "Smoothly fades volume over the last 10 seconds, pauses playback, syncs your stopping position to WebDAV, and drops Start & Stop bookmark pins.",
                color = MyLibColors.TextMuted,
                fontSize = 12.sp,
            )

            // Preset chips
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                presets.forEach { m ->
                    OutlinedButton(
                        onClick = { onSetMinutes(m); onDismiss() },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Text("${m}m", fontWeight = FontWeight.Bold, fontSize = 13.sp, color = MyLibColors.PurpleSoft)
                    }
                }
            }

            OutlinedButton(
                onClick = { onSetEndOfChapter(); onDismiss() },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            ) {
                Icon(Icons.Rounded.SkipNext, contentDescription = null, tint = MyLibColors.SkyLight)
                Spacer(Modifier.width(6.dp))
                Text("Stop at End of Current Chapter", color = MyLibColors.SkyLight, fontWeight = FontWeight.Bold)
            }

            // Custom minutes row
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = customMinsText,
                    onValueChange = { customMinsText = it.filter { ch -> ch.isDigit() }.take(3) },
                    label = { Text("Custom minutes (1–480)") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number, imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = {
                        customMinsText.toIntOrNull()?.let { onSetMinutes(it); onDismiss() }
                    }),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = {
                        val mins = customMinsText.toIntOrNull() ?: 30
                        onSetMinutes(mins)
                        onDismiss()
                    },
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("Start", fontWeight = FontWeight.Bold)
                }
            }

            if (sleepTimer.mode != SleepTimerMode.OFF) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    if (sleepTimer.mode == SleepTimerMode.MINUTES) {
                        OutlinedButton(
                            onClick = onExtend10m,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                        ) {
                            Text("+${shakeExtendMinutes} Minutes", color = MyLibColors.Emerald, fontWeight = FontWeight.Bold)
                        }
                    }
                    OutlinedButton(
                        onClick = { onCancelTimer(); onDismiss() },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(10.dp),
                    ) {
                        Text("Cancel Timer", color = MyLibColors.Rose, fontWeight = FontWeight.Bold)
                    }
                }
            }

            // Shake-to-extend inline toggle
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(MyLibColors.BgCard)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "📳 Shake phone to extend +${shakeExtendMinutes}m",
                        color = MyLibColors.TextPrimary,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        text = "Works during countdown and for 45s after fade-out pause",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(checked = shakeEnabled, onCheckedChange = onToggleShake)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BookmarksSheet(
    bookmarks: List<BookmarkPin>,
    currentChapterIndex: Int,
    currentPositionSec: Double,
    currentOverallPct: Double,
    saveStatusText: String,
    webDavStatus: String,
    onDismiss: () -> Unit,
    onAddBookmark: (String) -> Unit,
    onJumpToBookmark: (BookmarkPin) -> Unit,
    onDeleteBookmark: (String) -> Unit,
    onSyncNow: () -> Unit,
) {
    var noteInput by remember { mutableStateOf("") }
    val sortedBookmarks = remember(bookmarks) {
        bookmarks
            .sortedWith(compareByDescending<BookmarkPin> { it.createdAt }.thenByDescending { it.id })
            .take(MAX_BOOKMARKS_PER_BOOK)
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        contentColor = MyLibColors.TextPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Icon(Icons.Rounded.Bookmarks, contentDescription = null, tint = MyLibColors.SkyAccent)
                    Column {
                        Text(
                            text = "Bookmarks (${sortedBookmarks.size} / $MAX_BOOKMARKS_PER_BOOK)",
                            fontWeight = FontWeight.Bold,
                            fontSize = 16.sp,
                        )
                        Text(
                            text = "Last $MAX_BOOKMARKS_PER_BOOK saved • Most recent first • Tap to jump",
                            color = MyLibColors.TextMuted,
                            fontSize = 11.sp,
                        )
                    }
                }
                TextButton(onClick = onSyncNow) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = null, modifier = Modifier.size(18.dp), tint = MyLibColors.Emerald)
                    Spacer(Modifier.width(4.dp))
                    Text("Sync", fontSize = 12.sp, color = MyLibColors.Emerald)
                }
            }

            Text(
                text = "Current: Ch.${currentChapterIndex + 1} @ ${formatHms(currentPositionSec)} (${String.format("%.1f%%", currentOverallPct)}) • $webDavStatus",
                color = MyLibColors.TextSecondary,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = noteInput,
                    onValueChange = { noteInput = it },
                    placeholder = { Text("Optional note (or leave blank)...") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = {
                        onAddBookmark(noteInput)
                        noteInput = ""
                    }),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = {
                        onAddBookmark(noteInput)
                        noteInput = ""
                    },
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(Icons.Rounded.BookmarkAdd, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Save", fontWeight = FontWeight.Bold)
                }
            }

            if (sortedBookmarks.isEmpty()) {
                Text(
                    text = "No bookmarks saved for this book yet. Tap Save above or Bookmark on the player to record up to $MAX_BOOKMARKS_PER_BOOK positions with date & time.",
                    color = MyLibColors.TextMuted,
                    fontSize = 13.sp,
                    modifier = Modifier.padding(vertical = 12.dp),
                )
            } else {
                LazyColumn(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 380.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    itemsIndexed(sortedBookmarks, key = { _, pin -> pin.id }) { idx, pin ->
                        val dateTimeText = formatBookmarkDateTime(pin.createdAt).ifBlank { pin.createdAt }
                        val overallInfo = buildString {
                            if (pin.totalElapsedSec > 0.0) append(formatHms(pin.totalElapsedSec))
                            if (pin.progressPct > 0.0) {
                                if (isNotEmpty()) append(" • ")
                                append(String.format("%.1f%%", pin.progressPct))
                            }
                        }
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(12.dp))
                                .background(MyLibColors.BgCard)
                                .border(
                                    1.dp,
                                    if (idx == 0) MyLibColors.SkyAccent.copy(alpha = 0.6f) else MyLibColors.SkyAccent.copy(alpha = 0.25f),
                                    RoundedCornerShape(12.dp),
                                )
                                .clickable { onJumpToBookmark(pin); onDismiss() }
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(28.dp)
                                    .clip(CircleShape)
                                    .background(if (idx == 0) MyLibColors.SkyAccent.copy(alpha = 0.22f) else MyLibColors.BgSurface),
                                contentAlignment = Alignment.Center,
                            ) {
                                Text(
                                    text = "#${idx + 1}",
                                    color = if (idx == 0) MyLibColors.SkyLight else MyLibColors.TextMuted,
                                    fontSize = 11.sp,
                                    fontWeight = FontWeight.ExtraBold,
                                )
                            }
                            Column(
                                modifier = Modifier.weight(1f),
                                verticalArrangement = Arrangement.spacedBy(3.dp),
                            ) {
                                // Primary position line
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Text(
                                        text = "Ch.${pin.chapterIndex + 1} @ ${formatHms(pin.positionSec)}",
                                        color = MyLibColors.Emerald,
                                        fontFamily = FontFamily.Monospace,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.ExtraBold,
                                    )
                                    if (overallInfo.isNotBlank()) {
                                        Text(
                                            text = "($overallInfo)",
                                            color = MyLibColors.TextSecondary,
                                            fontFamily = FontFamily.Monospace,
                                            fontSize = 11.sp,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                                // Chapter title & optional label
                                Text(
                                    text = buildString {
                                        if (pin.label.isNotBlank()) append(pin.label)
                                        if (pin.chapterTitle.isNotBlank()) {
                                            if (isNotEmpty()) append(" • ")
                                            append(pin.chapterTitle)
                                        }
                                    },
                                    color = MyLibColors.SkyLight,
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 12.sp,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                // Date & time line
                                if (dateTimeText.isNotBlank()) {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                                    ) {
                                        Icon(
                                            imageVector = Icons.Rounded.Schedule,
                                            contentDescription = null,
                                            tint = MyLibColors.TextMuted,
                                            modifier = Modifier.size(12.dp),
                                        )
                                        Text(
                                            text = dateTimeText,
                                            color = MyLibColors.TextMuted,
                                            fontSize = 11.sp,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                            }
                            Icon(
                                imageVector = Icons.Rounded.PlayCircle,
                                contentDescription = "Jump to bookmark",
                                tint = MyLibColors.SkyAccent,
                                modifier = Modifier.size(22.dp),
                            )
                            IconButton(
                                onClick = { onDeleteBookmark(pin.id) },
                                modifier = Modifier.size(30.dp),
                            ) {
                                Icon(Icons.Rounded.Close, contentDescription = "Delete", tint = MyLibColors.Rose, modifier = Modifier.size(16.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChaptersSheet(
    chapters: List<AudiobookChapter>,
    activeIndex: Int,
    totalDurationSec: Double,
    companionPdfs: List<CompanionPdf>,
    onDismiss: () -> Unit,
    onSelectChapter: (Int) -> Unit,
    onOpenPdf: (CompanionPdf) -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        contentColor = MyLibColors.TextPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "Chapters (${chapters.size})",
                    fontWeight = FontWeight.Bold,
                    fontSize = 16.sp,
                )
                Text(
                    text = "Total: ${formatHms(totalDurationSec)}",
                    color = MyLibColors.Emerald,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Bold,
                )
            }

            if (companionPdfs.isNotEmpty()) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    companionPdfs.forEach { pdf ->
                        AssistChip(
                            onClick = { onOpenPdf(pdf) },
                            label = { Text(pdf.fileName, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                            leadingIcon = { Icon(Icons.Rounded.PictureAsPdf, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp)) },
                        )
                    }
                }
            }

            LazyColumn(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 380.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                items(chapters, key = { it.index }) { ch ->
                    val isActive = ch.index == activeIndex
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(9.dp))
                            .background(if (isActive) MyLibColors.PurplePrimary.copy(alpha = 0.25f) else MyLibColors.BgCard)
                            .border(
                                1.dp,
                                if (isActive) MyLibColors.PurpleLight.copy(alpha = 0.75f) else MyLibColors.BorderSubtle,
                                RoundedCornerShape(9.dp),
                            )
                            .clickable { onSelectChapter(ch.index); onDismiss() }
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        if (isActive) {
                            Icon(
                                Icons.AutoMirrored.Rounded.VolumeUp,
                                contentDescription = null,
                                tint = MyLibColors.PurpleLight,
                                modifier = Modifier.size(18.dp),
                            )
                            Spacer(Modifier.width(8.dp))
                        }
                        Text(
                            text = "${ch.index + 1}. ${ch.title}",
                            color = if (isActive) MyLibColors.PurpleSoft else MyLibColors.TextSecondary,
                            fontWeight = if (isActive) FontWeight.Bold else FontWeight.Normal,
                            fontSize = 13.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = formatHms(ch.durationSec),
                            color = MyLibColors.TextMuted,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 12.sp,
                        )
                    }
                }
            }
        }
    }
}

fun formatBytes(bytes: Long): String {
    if (bytes <= 0L) return "0 MB"
    val mb = bytes / (1024.0 * 1024.0)
    return if (mb >= 1024.0) String.format("%.2f GB", mb / 1024.0)
    else String.format("%.1f MB", mb)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AudioEnhancementSheet(
    volumeBoostDb: Int,
    skipSilence: Boolean,
    onDismiss: () -> Unit,
    onApply: (volumeBoostDb: Int, skipSilence: Boolean) -> Unit,
) {
    val boostLevels = listOf(0, 3, 6, 9, 12)

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        contentColor = MyLibColors.TextPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(Icons.Rounded.GraphicEq, contentDescription = null, tint = MyLibColors.SkyAccent)
                Text("Audio Boost & Silence Trim", fontWeight = FontWeight.Bold, fontSize = 16.sp, color = MyLibColors.TextPrimary)
            }

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = "Volume Boost (for quiet narrators or driving)",
                    color = MyLibColors.TextSecondary,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    boostLevels.forEach { db ->
                        val selected = volumeBoostDb == db
                        FilterChip(
                            selected = selected,
                            onClick = { onApply(db, skipSilence) },
                            label = {
                                Text(
                                    text = if (db == 0) "Off" else "+${db}dB",
                                    fontSize = 12.sp,
                                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                                )
                            },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(MyLibColors.BgCard)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Skip Silence",
                        color = MyLibColors.TextPrimary,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        text = "Automatically trims long pauses without changing narrator pitch",
                        color = MyLibColors.TextMuted,
                        fontSize = 11.sp,
                    )
                }
                Switch(
                    checked = skipSilence,
                    onCheckedChange = { onApply(volumeBoostDb, it) },
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BookDetailSheet(
    book: Audiobook,
    onDismiss: () -> Unit,
    onPlay: () -> Unit,
    onDownload: () -> Unit,
    onToggleInteresting: () -> Unit,
    onTagClick: (String) -> Unit,
    onAuthorClick: (String) -> Unit,
    onAddTag: (String) -> Unit,
    onRemoveTag: (String) -> Unit,
) {
    var newTagInput by remember { mutableStateOf("") }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        contentColor = MyLibColors.TextPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.Top,
            ) {
                AudiobookCover(
                    coverUrl = book.coverUrl,
                    title = book.title,
                    modifier = Modifier.size(84.dp),
                )
                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    Text(
                        text = book.title,
                        color = MyLibColors.TextPrimary,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.ExtraBold,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (book.authors.isNotBlank()) {
                        Text(
                            text = book.authors,
                            color = MyLibColors.SkyLight,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.clickable { onAuthorClick(book.authors); onDismiss() },
                        )
                    }
                    val metaLine = buildList {
                        if (book.publisher.isNotBlank()) add(book.publisher)
                        if (book.pubYear != null) add("${book.pubYear}")
                        if (book.addedDate.isNotBlank()) add("Added ${book.addedDate}")
                    }.joinToString(" • ")
                    if (metaLine.isNotBlank()) {
                        Text(metaLine, color = MyLibColors.TextMuted, fontSize = 11.sp)
                    }
                }
            }

            // Primary Actions Row: Play, Interesting Star, Offline Download
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = { onPlay(); onDismiss() },
                    modifier = Modifier.weight(1.2f),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(Icons.Rounded.PlayArrow, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Play", fontWeight = FontWeight.Bold)
                }
                OutlinedButton(
                    onClick = onToggleInteresting,
                    modifier = Modifier.weight(1.2f),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(
                        imageVector = if (book.isInteresting) Icons.Rounded.Star else Icons.Rounded.StarBorder,
                        contentDescription = "Interesting",
                        tint = if (book.isInteresting) Color(0xFFFBBF24) else MyLibColors.TextSecondary,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = if (book.isInteresting) "Interesting" else "Mark Star",
                        color = if (book.isInteresting) Color(0xFFFBBF24) else MyLibColors.TextPrimary,
                        fontWeight = FontWeight.Bold,
                        fontSize = 12.sp,
                        maxLines = 1,
                    )
                }
                if (!book.isDownloaded && book.source == AudiobookSource.MYLIBRARY_STREAM) {
                    OutlinedButton(
                        onClick = { onDownload(); onDismiss() },
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                    ) {
                        Icon(Icons.Rounded.DownloadForOffline, contentDescription = "Download", tint = MyLibColors.SkyAccent, modifier = Modifier.size(18.dp))
                    }
                }
            }

            // Tags Bookshelves Chips + Custom Tag Add
            Text("Tag Bookshelves (tap to browse)", color = MyLibColors.TextSecondary, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            if (book.tags.isNotEmpty()) {
                androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    items(book.tags, key = { it }) { tag ->
                        InputChip(
                            selected = false,
                            onClick = { onTagClick(tag); onDismiss() },
                            label = { Text(tag, fontSize = 12.sp) },
                            trailingIcon = {
                                Icon(
                                    Icons.Rounded.Close,
                                    contentDescription = "Remove $tag",
                                    modifier = Modifier
                                        .size(14.dp)
                                        .clickable { onRemoveTag(tag) },
                                )
                            },
                        )
                    }
                }
            }
            if (book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedTextField(
                        value = newTagInput,
                        onValueChange = { newTagInput = it },
                        placeholder = { Text("Add custom tag shelf...") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                        keyboardActions = KeyboardActions(onDone = {
                            if (newTagInput.isNotBlank()) {
                                onAddTag(newTagInput)
                                newTagInput = ""
                            }
                        }),
                        modifier = Modifier.weight(1f),
                    )
                    FilledTonalButton(
                        onClick = {
                            if (newTagInput.isNotBlank()) {
                                onAddTag(newTagInput)
                                newTagInput = ""
                            }
                        },
                        shape = RoundedCornerShape(10.dp),
                    ) {
                        Text("Add", fontWeight = FontWeight.Bold)
                    }
                }
            }

            // Synopsis
            if (book.descriptionSnippet.isNotBlank()) {
                Text("Synopsis", color = MyLibColors.TextSecondary, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                Text(
                    text = book.descriptionSnippet,
                    color = MyLibColors.TextPrimary,
                    fontSize = 13.sp,
                    lineHeight = 18.sp,
                )
            }
        }
    }
}
