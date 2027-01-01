package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
                    text = if (playerState.isAtEndOfBook) {
                        "✓ At End of Book (Ch.${playerState.chapterIndex + 1}/${book.chapters.size})"
                    } else {
                        "Ch.${playerState.chapterIndex + 1}: ${playerState.chapterTitle}"
                    },
                    color = if (playerState.isAtEndOfBook) MyLibColors.Emerald else MyLibColors.SkyAccent,
                    fontSize = 12.sp,
                    fontWeight = if (playerState.isAtEndOfBook) FontWeight.Bold else FontWeight.Normal,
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
                    imageVector = when {
                        playerState.isPlaying -> Icons.Rounded.Pause
                        playerState.isAtEndOfBook -> Icons.Rounded.Replay
                        else -> Icons.Rounded.PlayArrow
                    },
                    contentDescription = if (playerState.isAtEndOfBook) "Restart Book" else "Play/Pause",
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
    bookmarkSync: BookmarkSyncStatus? = null,
    onOpenEbookSync: (() -> Unit)? = null,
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
                    Text("Sync WebDAV", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = MyLibColors.Emerald)
                }
            }

            if (onOpenEbookSync != null) {
                OutlinedButton(
                    onClick = { onDismiss(); onOpenEbookSync() },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 9.dp),
                    border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.Emerald.copy(alpha = 0.65f)),
                ) {
                    Icon(Icons.Rounded.Sync, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(17.dp))
                    Spacer(Modifier.width(6.dp))
                    val syncSummary = when {
                        bookmarkSync?.hasPair == true && bookmarkSync.hasEbookPo ->
                            "Sync Audio (${String.format("%.1f%%", bookmarkSync.audioPct)}) ↔ Moon+ Ebook (${String.format("%.1f%%", bookmarkSync.ebookPct)})"
                        bookmarkSync?.hasPair == true ->
                            "Audio ↔ Moon+ Ebook Bookmark Sync"
                        else ->
                            "Sync Audio ↔ Moon+ Ebook Position"
                    }
                    Text(syncSummary, color = MyLibColors.Emerald, fontSize = 12.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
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
    chapterPauseSeconds: Int = 5,
    onDismiss: () -> Unit,
    onApply: (volumeBoostDb: Int, skipSilence: Boolean) -> Unit,
    onSetChapterPause: (Int) -> Unit = {},
) {
    val boostLevels = listOf(0, 3, 6, 9, 12)
    val pauseOptions = listOf(0, 3, 5, 8, 10, 15)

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
                Text("Audio, Chapter Pause & Silence Trim", fontWeight = FontWeight.Bold, fontSize = 16.sp, color = MyLibColors.TextPrimary)
            }

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = "Pause Between Chapters (breathing room at chapter transitions)",
                    color = MyLibColors.TextSecondary,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    pauseOptions.forEach { sec ->
                        val selected = chapterPauseSeconds == sec
                        FilterChip(
                            selected = selected,
                            onClick = { onSetChapterPause(sec) },
                            label = {
                                Text(
                                    text = if (sec == 0) "Off" else "${sec}s",
                                    fontSize = 12.sp,
                                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                                )
                            },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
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
    onOpenBookmarkSync: (() -> Unit)? = null,
    onDeleteDownloadOnly: (() -> Unit)? = null,
    onRemoveFromPhone: (() -> Unit)? = null,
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
                if (book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                    OutlinedButton(
                        onClick = { onDownload(); onDismiss() },
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                    ) {
                        Icon(Icons.Rounded.DownloadForOffline, contentDescription = "Download", tint = MyLibColors.SkyAccent, modifier = Modifier.size(17.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            text = if (book.isDownloaded) "Update" else "Download",
                            color = MyLibColors.SkyLight,
                            fontWeight = FontWeight.Bold,
                            fontSize = 12.sp,
                            maxLines = 1,
                        )
                    }
                }
            }

            if (onOpenBookmarkSync != null && book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                OutlinedButton(
                    onClick = { onDismiss(); onOpenBookmarkSync() },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                    border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.Emerald.copy(alpha = 0.6f)),
                ) {
                    Icon(Icons.Rounded.Sync, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(17.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Sync Audio ↔ Moon+ Ebook Bookmark", color = MyLibColors.Emerald, fontWeight = FontWeight.Bold, fontSize = 13.sp)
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

            if (onDeleteDownloadOnly != null || onRemoveFromPhone != null) {
                HorizontalDivider(color = MyLibColors.BorderSubtle)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    if (onDeleteDownloadOnly != null && book.isDownloaded && book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                        OutlinedButton(
                            onClick = { onDismiss(); onDeleteDownloadOnly() },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                        ) {
                            Icon(Icons.Rounded.CloudOff, contentDescription = null, tint = MyLibColors.TextSecondary, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(5.dp))
                            Text("Delete Download", color = MyLibColors.TextPrimary, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
                        }
                    }
                    if (onRemoveFromPhone != null) {
                        OutlinedButton(
                            onClick = { onDismiss(); onRemoveFromPhone() },
                            modifier = Modifier.weight(1.25f),
                            shape = RoundedCornerShape(10.dp),
                            border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.Rose.copy(alpha = 0.6f)),
                        ) {
                            Icon(Icons.Rounded.DeleteOutline, contentDescription = null, tint = MyLibColors.Rose, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(5.dp))
                            Text("Remove from Phone", color = MyLibColors.Rose, fontSize = 12.sp, fontWeight = FontWeight.Bold, maxLines = 1)
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun ConfirmRemoveFromPhoneDialog(
    book: Audiobook,
    onDismiss: () -> Unit,
    onConfirmRemoveEntirely: () -> Unit,
    onDeleteDownloadOnly: (() -> Unit)? = null,
) {
    val hasAppDownload = book.isDownloaded && book.source != AudiobookSource.LOCAL_DOWNLOADS && onDeleteDownloadOnly != null
    val isLocalFile = book.source == AudiobookSource.LOCAL_DOWNLOADS
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
        titleContentColor = MyLibColors.TextPrimary,
        textContentColor = MyLibColors.TextSecondary,
        title = {
            Text(
                text = "Remove from This Phone?",
                fontWeight = FontWeight.ExtraBold,
                fontSize = 17.sp,
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = "\"${book.title}\"",
                    color = MyLibColors.TextPrimary,
                    fontWeight = FontWeight.Bold,
                    fontSize = 14.sp,
                )
                Text(
                    text = if (isLocalFile) {
                        "Removes this audiobook from the phone app (deletes the local phone audio file if permitted and hides it on this device)."
                    } else {
                        "Removes this audiobook completely from your phone app (deletes any offline download & local phone state, and hides it on this phone).\n\nYour MyLibrary server copy is NOT affected, and you can restore hidden books anytime in Settings."
                    },
                    fontSize = 13.sp,
                    lineHeight = 18.sp,
                )
                if (hasAppDownload) {
                    OutlinedButton(
                        onClick = {
                            onDismiss()
                            onDeleteDownloadOnly?.invoke()
                        },
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(10.dp),
                    ) {
                        Icon(Icons.Rounded.CloudOff, contentDescription = null, tint = MyLibColors.SkyLight, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Delete Offline Download Only (Keep in Library)", color = MyLibColors.SkyLight, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                }
            }
        },
        confirmButton = {
            Button(
                onClick = {
                    onDismiss()
                    onConfirmRemoveEntirely()
                },
                colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.Rose),
                shape = RoundedCornerShape(10.dp),
            ) {
                Text("Remove from Phone", color = Color.White, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Cancel", color = MyLibColors.TextSecondary)
            }
        },
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BookmarkSyncSheet(
    bookTitle: String = "",
    syncStatus: BookmarkSyncStatus?,
    busy: Boolean,
    feedbackMessage: String? = null,
    feedbackIsError: Boolean = false,
    onDismiss: () -> Unit,
    onRefresh: () -> Unit,
    onSync: (String) -> Unit,
    onRevert: (Int) -> Unit,
    onSyncWebDavAll: (() -> Unit)? = null,
    linkSearchResults: EbookLinkSearchResult? = null,
    linkSearchLoading: Boolean = false,
    onSearchEbooks: ((String) -> Unit)? = null,
    onSetLink: ((String, String, String, String) -> Unit)? = null,
    onDeleteLink: (() -> Unit)? = null,
    onAutoLink: (() -> Unit)? = null,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MyLibColors.BgSurface,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 18.dp, vertical = 12.dp)
                .verticalScroll(androidx.compose.foundation.rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        "Audio ↔ Ebook Bookmark Sync",
                        color = MyLibColors.TextPrimary,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    val subTitle = syncStatus?.audioTitle?.ifBlank { bookTitle } ?: bookTitle
                    if (subTitle.isNotBlank()) {
                        Text(
                            text = subTitle,
                            color = MyLibColors.TextMuted,
                            fontSize = 12.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                TextButton(onClick = onRefresh, enabled = !busy) {
                    Icon(Icons.Rounded.Refresh, contentDescription = null, tint = MyLibColors.SkyLight, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Refresh", color = MyLibColors.SkyLight, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                }
            }

            if (syncStatus == null) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 16.dp),
                    horizontalArrangement = Arrangement.Center,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CircularProgressIndicator(color = MyLibColors.Emerald, strokeWidth = 2.5.dp, modifier = Modifier.size(22.dp))
                    Spacer(Modifier.width(10.dp))
                    Text("Checking MyLibrary & Moon+ WebDAV bookmarks...", color = MyLibColors.TextSecondary, fontSize = 13.sp)
                }
            } else if (!syncStatus.hasPair) {
                LinkedEbookBookmarkCard(
                    syncStatus = syncStatus,
                    busy = busy,
                    linkSearchResults = linkSearchResults,
                    linkSearchLoading = linkSearchLoading,
                    onSearchEbooks = onSearchEbooks,
                    onSetLink = onSetLink,
                    onDeleteLink = onDeleteLink,
                    onAutoLink = onAutoLink,
                )
                if (!feedbackMessage.isNullOrBlank()) {
                    val accent = if (feedbackIsError) Color(0xFFFBBF24) else MyLibColors.Emerald
                    Surface(
                        color = accent.copy(alpha = 0.14f),
                        shape = RoundedCornerShape(10.dp),
                        border = androidx.compose.foundation.BorderStroke(1.dp, accent.copy(alpha = 0.6f)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Icon(
                                imageVector = if (feedbackIsError) Icons.Rounded.Info else Icons.Rounded.CheckCircle,
                                contentDescription = null,
                                tint = accent,
                                modifier = Modifier.size(18.dp),
                            )
                            Text(
                                text = feedbackMessage,
                                color = MyLibColors.TextPrimary,
                                fontSize = 12.sp,
                                lineHeight = 16.sp,
                            )
                        }
                    }
                }
            } else {
                LinkedEbookBookmarkCard(
                    syncStatus = syncStatus,
                    busy = busy,
                    linkSearchResults = linkSearchResults,
                    linkSearchLoading = linkSearchLoading,
                    onSearchEbooks = onSearchEbooks,
                    onSetLink = onSetLink,
                    onDeleteLink = onDeleteLink,
                    onAutoLink = onAutoLink,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(
                        modifier = Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(10.dp))
                            .background(MyLibColors.BgCard)
                            .border(1.dp, MyLibColors.PurpleLight.copy(alpha = 0.45f), RoundedCornerShape(10.dp))
                            .padding(10.dp),
                    ) {
                        Text("🎧 Audiobook", color = MyLibColors.PurpleLight, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        Text(
                            text = syncStatus.audioLabel.ifBlank { String.format("%.1f%%", syncStatus.audioPct) },
                            color = MyLibColors.TextPrimary,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                    Column(
                        modifier = Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(10.dp))
                            .background(MyLibColors.BgCard)
                            .border(
                                1.dp,
                                if (syncStatus.hasEbookPo) MyLibColors.Emerald.copy(alpha = 0.55f) else MyLibColors.SkyAccent.copy(alpha = 0.4f),
                                RoundedCornerShape(10.dp),
                            )
                            .padding(10.dp),
                    ) {
                        Text("📖 Ebook (Moon+)", color = MyLibColors.SkyAccent, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        Text(
                            text = syncStatus.ebookLabel.ifBlank { String.format("%.1f%%", syncStatus.ebookPct) },
                            color = if (syncStatus.hasEbookPo) MyLibColors.Emerald else MyLibColors.TextMuted,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                        )
                        if (syncStatus.ebookPoFile.isNotBlank()) {
                            Text(
                                text = syncStatus.ebookPoFile,
                                color = MyLibColors.TextMuted,
                                fontSize = 9.sp,
                                fontFamily = FontFamily.Monospace,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }

                Button(
                    onClick = { onSync("furthest") },
                    enabled = !busy && (syncStatus.furthestPct > 0.0),
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.Emerald),
                ) {
                    if (busy) {
                        CircularProgressIndicator(color = Color.Black, strokeWidth = 2.dp, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(8.dp))
                        Text("Syncing...", fontWeight = FontWeight.ExtraBold, color = Color.Black)
                    } else {
                        Text(
                            text = "Sync to Furthest (${String.format("%.1f%%", syncStatus.furthestPct)})",
                            fontWeight = FontWeight.ExtraBold,
                            color = Color.Black,
                        )
                    }
                }

                if (!feedbackMessage.isNullOrBlank()) {
                    val accent = if (feedbackIsError) Color(0xFFFBBF24) else MyLibColors.Emerald
                    Surface(
                        color = accent.copy(alpha = 0.14f),
                        shape = RoundedCornerShape(10.dp),
                        border = androidx.compose.foundation.BorderStroke(1.dp, accent.copy(alpha = 0.6f)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Icon(
                                imageVector = if (feedbackIsError) Icons.Rounded.Info else Icons.Rounded.CheckCircle,
                                contentDescription = null,
                                tint = accent,
                                modifier = Modifier.size(18.dp),
                            )
                            Text(
                                text = feedbackMessage,
                                color = MyLibColors.TextPrimary,
                                fontSize = 12.sp,
                                lineHeight = 16.sp,
                            )
                        }
                    }
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = { onSync("audio") },
                        enabled = !busy,
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(
                            text = "Set Moon+ ← Audio (${String.format("%.0f%%", syncStatus.audioPct)})",
                            color = MyLibColors.PurpleSoft,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                        )
                    }
                    OutlinedButton(
                        onClick = { onSync("ebook") },
                        enabled = !busy && syncStatus.hasEbookPo,
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(
                            text = if (syncStatus.hasEbookPo) {
                                "Set Audio ← Moon+ (${String.format("%.0f%%", syncStatus.ebookPct)})"
                            } else {
                                "No Moon+ .po Found"
                            },
                            color = if (syncStatus.hasEbookPo) MyLibColors.SkyLight else MyLibColors.TextMuted,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                        )
                    }
                }

                Text("Sync History (tap Revert to undo)", color = MyLibColors.TextSecondary, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                if (syncStatus.history.isEmpty()) {
                    Text("No sync history yet.", color = MyLibColors.TextMuted, fontSize = 12.sp)
                } else {
                    syncStatus.history.take(8).forEach { h ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(8.dp))
                                .background(MyLibColors.BgCard)
                                .padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(h.summary.ifBlank { h.mode }, color = MyLibColors.TextPrimary, fontSize = 11.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                Text("${h.createdAt} • ${h.sourceDevice}", color = MyLibColors.TextMuted, fontSize = 10.sp)
                            }
                            if (!h.reverted && h.mode != "revert") {
                                TextButton(onClick = { onRevert(h.id) }, enabled = !busy) {
                                    Text("Revert", color = Color(0xFFFBBF24), fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                }
                            } else {
                                Text(if (h.reverted) "Reverted" else "Undo", color = MyLibColors.TextMuted, fontSize = 10.sp)
                            }
                        }
                    }
                }
            }

            if (onSyncWebDavAll != null) {
                HorizontalDivider(color = MyLibColors.BorderSubtle)
                OutlinedButton(
                    onClick = { onSyncWebDavAll() },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Sync All Audiobook Positions (WebDAV)", color = MyLibColors.SkyLight, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                }
            }
            Spacer(Modifier.height(14.dp))
        }
    }
}

@Composable
private fun LinkedEbookBookmarkCard(
    syncStatus: BookmarkSyncStatus,
    busy: Boolean,
    linkSearchResults: EbookLinkSearchResult?,
    linkSearchLoading: Boolean,
    onSearchEbooks: ((String) -> Unit)?,
    onSetLink: ((String, String, String, String) -> Unit)?,
    onDeleteLink: (() -> Unit)?,
    onAutoLink: (() -> Unit)?,
) {
    var showEditor by remember { mutableStateOf(false) }
    var queryText by remember { mutableStateOf("") }
    var poOverride by remember(syncStatus.ebookPoFile, syncStatus.linkedEbook?.moonPoFile) {
        mutableStateOf(syncStatus.linkedEbook?.moonPoFile?.ifBlank { syncStatus.ebookPoFile } ?: "")
    }

    val linked = syncStatus.linkedEbook
    val isUnlinked = syncStatus.isUnlinked || linked?.unlinked == true
    val (badgeLabel, badgeColor) = when {
        isUnlinked -> "UNLINKED" to Color(0xFFFBBF24)
        linked?.mode == "manual" -> "MANUAL LINK" to MyLibColors.SkyLight
        syncStatus.hasPair -> "SAVED IN BOOKMARK" to MyLibColors.Emerald
        else -> "NO EBOOK LINK" to MyLibColors.TextMuted
    }

    Surface(
        color = MyLibColors.BgCard,
        shape = RoundedCornerShape(10.dp),
        border = androidx.compose.foundation.BorderStroke(
            1.dp,
            if (syncStatus.hasPair) badgeColor.copy(alpha = 0.45f) else MyLibColors.BorderSubtle
        ),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Icon(
                        imageVector = if (isUnlinked || !syncStatus.hasPair) Icons.Rounded.LinkOff else Icons.Rounded.Link,
                        contentDescription = null,
                        tint = badgeColor,
                        modifier = Modifier.size(16.dp),
                    )
                    Text(
                        text = "Linked Ebook / EPUB",
                        color = MyLibColors.TextPrimary,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
                Box(
                    modifier = Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .background(badgeColor.copy(alpha = 0.16f))
                        .border(1.dp, badgeColor.copy(alpha = 0.55f), RoundedCornerShape(6.dp))
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = badgeLabel,
                        color = badgeColor,
                        fontSize = 9.sp,
                        fontWeight = FontWeight.ExtraBold,
                    )
                }
            }

            if (syncStatus.hasPair) {
                val displayBookTitle = syncStatus.bookTitle.ifBlank { linked?.bookTitle.orEmpty() }
                val displayAuthors = syncStatus.bookAuthors.ifBlank { linked?.bookAuthors.orEmpty() }
                val activeFileId = linked?.epubFileId.orEmpty()
                val activeFileName = linked?.epubFileName?.ifBlank {
                    syncStatus.attachedFiles.firstOrNull()?.fileName.orEmpty()
                } ?: syncStatus.attachedFiles.firstOrNull()?.fileName.orEmpty()

                if (displayBookTitle.isNotBlank()) {
                    Text(
                        text = displayBookTitle + if (displayAuthors.isNotBlank()) " — $displayAuthors" else "",
                        color = MyLibColors.TextPrimary,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                if (activeFileName.isNotBlank()) {
                    Text(
                        text = "EPUB: $activeFileName",
                        color = MyLibColors.SkyLight,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                val poFile = syncStatus.ebookPoFile.ifBlank { linked?.moonPoFile.orEmpty() }
                if (poFile.isNotBlank()) {
                    Text(
                        text = "Moon+ .po: $poFile",
                        color = MyLibColors.TextMuted,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }

                // 1-tap edition switcher when this book has multiple attached EPUB/ebook files
                if (syncStatus.attachedFiles.size > 1 && onSetLink != null) {
                    Text(
                        text = "Attached Ebook Editions (${syncStatus.attachedFiles.size}) — tap to switch:",
                        color = MyLibColors.TextSecondary,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        syncStatus.attachedFiles.forEach { f ->
                            val isSelected = (activeFileId.isNotBlank() && f.fileId == activeFileId) ||
                                (activeFileId.isBlank() && f.fileName == activeFileName)
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(7.dp))
                                    .background(if (isSelected) MyLibColors.SkyAccent.copy(alpha = 0.16f) else MyLibColors.BgSurface)
                                    .border(
                                        1.dp,
                                        if (isSelected) MyLibColors.SkyLight.copy(alpha = 0.7f) else MyLibColors.BorderSubtle,
                                        RoundedCornerShape(7.dp),
                                    )
                                    .clickable(enabled = !busy) {
                                        onSetLink(
                                            syncStatus.bookItemId,
                                            f.fileId,
                                            f.fileName,
                                            linked?.moonPoFile.orEmpty(),
                                        )
                                    }
                                    .padding(horizontal = 9.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = f.fileName,
                                        color = if (isSelected) MyLibColors.TextPrimary else MyLibColors.TextSecondary,
                                        fontSize = 10.sp,
                                        fontFamily = FontFamily.Monospace,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = "${f.fileFormat} • ${String.format("%.2f MB", f.fileSizeMb)}",
                                        color = MyLibColors.TextMuted,
                                        fontSize = 9.sp,
                                    )
                                }
                                Text(
                                    text = if (isSelected) "Linked ✓" else "Use",
                                    color = if (isSelected) MyLibColors.Emerald else MyLibColors.SkyLight,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                    modifier = Modifier.padding(start = 8.dp),
                                )
                            }
                        }
                    }
                }

                // 1-tap Moon+ .po switcher when multiple matching Moon+ .po files exist
                if (syncStatus.candidatePoFiles.size > 1 && onSetLink != null) {
                    Text(
                        text = "Moon+ Bookmark (.po) Files — tap to switch:",
                        color = MyLibColors.TextSecondary,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        syncStatus.candidatePoFiles.take(4).forEach { po ->
                            val isSelected = po.poFile == syncStatus.ebookPoFile
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(7.dp))
                                    .background(if (isSelected) MyLibColors.Emerald.copy(alpha = 0.14f) else MyLibColors.BgSurface)
                                    .border(
                                        1.dp,
                                        if (isSelected) MyLibColors.Emerald.copy(alpha = 0.65f) else MyLibColors.BorderSubtle,
                                        RoundedCornerShape(7.dp),
                                    )
                                    .clickable(enabled = !busy) {
                                        onSetLink(
                                            syncStatus.bookItemId,
                                            linked?.epubFileId.orEmpty(),
                                            linked?.epubFileName.orEmpty(),
                                            po.poFile,
                                        )
                                    }
                                    .padding(horizontal = 9.dp, vertical = 5.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = "${po.poFile} (${String.format("%.1f%%", po.pct)})",
                                    color = if (isSelected) MyLibColors.TextPrimary else MyLibColors.TextSecondary,
                                    fontSize = 10.sp,
                                    fontFamily = FontFamily.Monospace,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(
                                    text = if (isSelected) "Active ✓" else "Select",
                                    color = if (isSelected) MyLibColors.Emerald else MyLibColors.SkyLight,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                    modifier = Modifier.padding(start = 8.dp),
                                )
                            }
                        }
                    }
                }
            } else {
                Text(
                    text = if (isUnlinked) {
                        "Ebook link was deleted from this audiobook's bookmark. Tap Auto-Link to re-detect automatically, or Search & Link to choose an EPUB manually."
                    } else {
                        "No matching ebook (EPUB/PDF/MOBI) was auto-detected in MyLibrary yet. Tap Search & Link to connect an ebook to this audiobook's bookmark."
                    },
                    color = MyLibColors.TextSecondary,
                    fontSize = 12.sp,
                    lineHeight = 16.sp,
                )
            }

            // Link management action buttons: Change/Search, Auto-Link, Delete Link
            if (onSearchEbooks != null || onAutoLink != null || onDeleteLink != null) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (onSearchEbooks != null && onSetLink != null) {
                        OutlinedButton(
                            onClick = {
                                val next = !showEditor
                                showEditor = next
                                if (next) {
                                    onSearchEbooks(queryText.ifBlank { "__auto__" })
                                }
                            },
                            enabled = !busy,
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            modifier = Modifier.height(32.dp),
                        ) {
                            Icon(Icons.Rounded.Search, contentDescription = null, tint = MyLibColors.SkyLight, modifier = Modifier.size(14.dp))
                            Spacer(Modifier.width(4.dp))
                            Text(
                                text = if (showEditor) "Hide Picker" else if (syncStatus.hasPair) "Change EPUB" else "Search & Link",
                                color = MyLibColors.SkyLight,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                    if (onAutoLink != null) {
                        OutlinedButton(
                            onClick = {
                                showEditor = false
                                onAutoLink()
                            },
                            enabled = !busy,
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            modifier = Modifier.height(32.dp),
                        ) {
                            Icon(Icons.Rounded.Refresh, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(14.dp))
                            Spacer(Modifier.width(4.dp))
                            Text("Auto-Link", color = MyLibColors.Emerald, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                    if (onDeleteLink != null && (syncStatus.hasPair || (linked != null && !linked.unlinked))) {
                        OutlinedButton(
                            onClick = {
                                showEditor = false
                                onDeleteLink()
                            },
                            enabled = !busy,
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            modifier = Modifier.height(32.dp),
                        ) {
                            Icon(Icons.Rounded.DeleteOutline, contentDescription = null, tint = Color(0xFFF87171), modifier = Modifier.size(14.dp))
                            Spacer(Modifier.width(3.dp))
                            Text("Unlink", color = Color(0xFFF87171), fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }

            // Expandable Search & Link Ebook / Moon+ .po Picker
            if (showEditor && onSearchEbooks != null && onSetLink != null) {
                HorizontalDivider(color = MyLibColors.BorderSubtle)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = queryText,
                        onValueChange = { queryText = it },
                        placeholder = {
                            Text("Search MyLibrary ebooks (title/author)...", fontSize = 11.sp, color = MyLibColors.TextMuted)
                        },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(
                            onSearch = { onSearchEbooks(queryText.ifBlank { "__auto__" }) }
                        ),
                        modifier = Modifier.weight(1f),
                        textStyle = LocalTextStyle.current.copy(fontSize = 12.sp, color = MyLibColors.TextPrimary),
                    )
                    Button(
                        onClick = { onSearchEbooks(queryText.ifBlank { "__auto__" }) },
                        enabled = !linkSearchLoading && !busy,
                        colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.SkyAccent),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                    ) {
                        Text("Find", color = Color.Black, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                }

                val poChoices = linkSearchResults?.moonPoFiles.orEmpty()
                if (poChoices.isNotEmpty()) {
                    Text(
                        text = "Optional Moon+ .po Bookmark Override:",
                        color = MyLibColors.TextSecondary,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(6.dp))
                                .background(if (poOverride.isBlank()) MyLibColors.SkyAccent.copy(alpha = 0.14f) else MyLibColors.BgSurface)
                                .clickable { poOverride = "" }
                                .padding(horizontal = 8.dp, vertical = 4.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text("Auto-match Moon+ .po for chosen book", color = MyLibColors.TextSecondary, fontSize = 10.sp)
                            if (poOverride.isBlank()) {
                                Text("Default ✓", color = MyLibColors.SkyLight, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        poChoices.take(5).forEach { po ->
                            val sel = poOverride == po.poFile
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(if (sel) MyLibColors.Emerald.copy(alpha = 0.16f) else MyLibColors.BgSurface)
                                    .clickable { poOverride = po.poFile }
                                    .padding(horizontal = 8.dp, vertical = 4.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = "${po.poFile} (${String.format("%.1f%%", po.pct)})",
                                    color = if (sel) MyLibColors.TextPrimary else MyLibColors.TextMuted,
                                    fontSize = 10.sp,
                                    fontFamily = FontFamily.Monospace,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                if (sel) {
                                    Text("Selected ✓", color = MyLibColors.Emerald, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                        }
                    }
                }

                if (linkSearchLoading) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 8.dp),
                        horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        CircularProgressIndicator(color = MyLibColors.SkyLight, strokeWidth = 2.dp, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(8.dp))
                        Text("Searching MyLibrary ebooks...", color = MyLibColors.TextSecondary, fontSize = 12.sp)
                    }
                } else if (linkSearchResults != null) {
                    if (linkSearchResults.candidates.isEmpty()) {
                        Text(
                            text = "No matching ebooks found. Try a shorter title or author keyword.",
                            color = MyLibColors.TextMuted,
                            fontSize = 11.sp,
                        )
                    } else {
                        Text(
                            text = "Tap Link on any ebook / EPUB file below to save it into this audiobook's bookmark:",
                            color = MyLibColors.TextSecondary,
                            fontSize = 10.sp,
                        )
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            linkSearchResults.candidates.take(12).forEach { cand ->
                                Column(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clip(RoundedCornerShape(8.dp))
                                        .background(MyLibColors.BgSurface)
                                        .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(8.dp))
                                        .padding(9.dp),
                                    verticalArrangement = Arrangement.spacedBy(5.dp),
                                ) {
                                    Text(
                                        text = cand.title,
                                        color = MyLibColors.TextPrimary,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    if (cand.authors.isNotBlank()) {
                                        Text(
                                            text = cand.authors,
                                            color = MyLibColors.TextMuted,
                                            fontSize = 10.sp,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                    val chosenPo = poOverride.ifBlank { cand.defaultPoFile }
                                    if (chosenPo.isNotBlank()) {
                                        Text(
                                            text = "Moon+: $chosenPo",
                                            color = MyLibColors.Emerald,
                                            fontSize = 9.sp,
                                            fontFamily = FontFamily.Monospace,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                    if (cand.files.isEmpty()) {
                                        OutlinedButton(
                                            onClick = {
                                                onSetLink(cand.bookItemId, "", "", chosenPo)
                                                showEditor = false
                                            },
                                            enabled = !busy,
                                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                            modifier = Modifier.height(30.dp),
                                        ) {
                                            Text("Link Book", color = MyLibColors.Emerald, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                        }
                                    } else {
                                        cand.files.forEach { f ->
                                            Row(
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .clip(RoundedCornerShape(6.dp))
                                                    .background(MyLibColors.BgCard)
                                                    .padding(horizontal = 8.dp, vertical = 5.dp),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.SpaceBetween,
                                            ) {
                                                Column(modifier = Modifier.weight(1f)) {
                                                    Text(
                                                        text = f.fileName,
                                                        color = MyLibColors.SkyLight,
                                                        fontSize = 10.sp,
                                                        fontFamily = FontFamily.Monospace,
                                                        maxLines = 1,
                                                        overflow = TextOverflow.Ellipsis,
                                                    )
                                                    Text(
                                                        text = "${f.fileFormat} • ${String.format("%.2f MB", f.fileSizeMb)}",
                                                        color = MyLibColors.TextMuted,
                                                        fontSize = 9.sp,
                                                    )
                                                }
                                                TextButton(
                                                    onClick = {
                                                        onSetLink(cand.bookItemId, f.fileId, f.fileName, chosenPo)
                                                        showEditor = false
                                                    },
                                                    enabled = !busy,
                                                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                                                ) {
                                                    Text("Link", color = MyLibColors.Emerald, fontSize = 11.sp, fontWeight = FontWeight.ExtraBold)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
