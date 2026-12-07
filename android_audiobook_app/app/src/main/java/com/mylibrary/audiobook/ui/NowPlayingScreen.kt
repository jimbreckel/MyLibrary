package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.*
import com.mylibrary.audiobook.player.AudiobookPlayerController
import com.mylibrary.audiobook.player.PlayerUiState

@Composable
fun NowPlayingScreen(
    playerState: PlayerUiState,
    controller: AudiobookPlayerController,
    shakeEnabled: Boolean,
    shakeExtendMinutes: Int,
    webDavStatus: String,
    onToggleShake: (Boolean) -> Unit,
    onCollapse: () -> Unit,
    onSyncBookmarksNow: () -> Unit,
    onOpenPdf: (CompanionPdf) -> Unit,
) {
    val book = playerState.currentBook ?: return
    var showSleepSheet by remember { mutableStateOf(false) }
    var showBookmarksSheet by remember { mutableStateOf(false) }
    var showChaptersSheet by remember { mutableStateOf(false) }
    var showSpeedMenu by remember { mutableStateOf(false) }

    var isScrubbing by remember { mutableStateOf(false) }
    var scrubValueSec by remember { mutableStateOf(0f) }

    val displayPosSec = if (isScrubbing) scrubValueSec.toDouble() else playerState.positionSec
    val chapterDurSec = playerState.chapterDurationSec.coerceAtLeast(1.0)

    val sourceBadge = when (book.source) {
        AudiobookSource.MYLIBRARY_STREAM -> "Streaming • MyLibrary" to MyLibColors.SkyAccent
        AudiobookSource.MYLIBRARY_DOWNLOADED -> "Offline Download • MyLibrary" to MyLibColors.Emerald
        AudiobookSource.LOCAL_DOWNLOADS -> "Local Downloads" to MyLibColors.PurpleLight
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.verticalGradient(
                    listOf(Color(0xFF170F2B), MyLibColors.BgSurface, MyLibColors.BgDeep)
                )
            )
            .statusBarsPadding()
            .navigationBarsPadding()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        // Top Header Bar
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            IconButton(onClick = onCollapse) {
                Icon(Icons.Rounded.KeyboardArrowDown, contentDescription = "Minimize", tint = MyLibColors.TextPrimary, modifier = Modifier.size(30.dp))
            }
            Surface(
                color = sourceBadge.second.copy(alpha = 0.18f),
                shape = RoundedCornerShape(999.dp),
                border = androidx.compose.foundation.BorderStroke(1.dp, sourceBadge.second.copy(alpha = 0.55f)),
            ) {
                Text(
                    text = sourceBadge.first,
                    color = sourceBadge.second,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                )
            }
            IconButton(onClick = { showChaptersSheet = true }) {
                Icon(Icons.Rounded.FormatListNumbered, contentDescription = "Chapters", tint = MyLibColors.TextPrimary)
            }
        }

        Spacer(Modifier.height(14.dp))

        // Large Cover Art
        AudiobookCover(
            coverUrl = book.coverUrl,
            title = book.title,
            modifier = Modifier
                .size(230.dp)
                .clip(RoundedCornerShape(18.dp)),
        )

        Spacer(Modifier.height(18.dp))

        // Title, Author, Active Chapter & Overall Progress
        Text(
            text = book.title,
            color = MyLibColors.TextPrimary,
            fontSize = 20.sp,
            fontWeight = FontWeight.Bold,
            textAlign = TextAlign.Center,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        if (book.authors.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(
                text = book.authors,
                color = MyLibColors.TextSecondary,
                fontSize = 14.sp,
                textAlign = TextAlign.Center,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Spacer(Modifier.height(6.dp))
        Text(
            text = "Ch. ${playerState.chapterIndex + 1}/${book.chapters.size}: ${playerState.chapterTitle}",
            color = MyLibColors.SkyAccent,
            fontSize = 13.sp,
            fontWeight = FontWeight.SemiBold,
            textAlign = TextAlign.Center,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Spacer(Modifier.height(3.dp))
        Text(
            text = "${String.format("%.1f%%", playerState.overallProgressPct)} of book (${formatHms(playerState.totalElapsedSec)} / ${formatHms(playerState.totalDurationSec)})",
            color = MyLibColors.TextMuted,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace,
        )

        // Active Sleep Timer Countdown Banner
        if (playerState.sleepTimer.mode != SleepTimerMode.OFF || playerState.sleepTimer.statusNote.isNotBlank()) {
            Spacer(Modifier.height(10.dp))
            val bannerText = when (playerState.sleepTimer.mode) {
                SleepTimerMode.MINUTES -> "💤 Stops in ${formatHms(playerState.sleepTimer.remainingSec.toDouble())}"
                SleepTimerMode.END_OF_CHAPTER -> "💤 Stops at End of Chapter"
                SleepTimerMode.OFF -> playerState.sleepTimer.statusNote
            }
            Row(
                modifier = Modifier
                    .clip(RoundedCornerShape(999.dp))
                    .background(MyLibColors.PurplePrimary.copy(alpha = 0.24f))
                    .border(1.dp, MyLibColors.PurpleLight.copy(alpha = 0.65f), RoundedCornerShape(999.dp))
                    .clickable { showSleepSheet = true }
                    .padding(horizontal = 14.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(bannerText, color = MyLibColors.PurpleSoft, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                if (playerState.sleepTimer.mode == SleepTimerMode.MINUTES) {
                    Text(
                        text = "+10m",
                        color = MyLibColors.Emerald,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.ExtraBold,
                        modifier = Modifier.clickable { controller.extendSleepTimer(10) },
                    )
                }
            }
        }

        Spacer(Modifier.height(16.dp))

        // Chapter Scrubber
        Slider(
            value = displayPosSec.toFloat().coerceIn(0f, chapterDurSec.toFloat()),
            onValueChange = {
                isScrubbing = true
                scrubValueSec = it
            },
            onValueChangeFinished = {
                isScrubbing = false
                controller.seekToSec(scrubValueSec.toDouble())
            },
            valueRange = 0f..chapterDurSec.toFloat(),
            colors = SliderDefaults.colors(
                thumbColor = MyLibColors.PurpleLight,
                activeTrackColor = MyLibColors.PurplePrimary,
                inactiveTrackColor = MyLibColors.BgCard,
            ),
            modifier = Modifier.fillMaxWidth(),
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(formatHms(displayPosSec), color = MyLibColors.TextSecondary, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
            Text("-${formatHms((chapterDurSec - displayPosSec).coerceAtLeast(0.0))}", color = MyLibColors.TextMuted, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
            Text(formatHms(chapterDurSec), color = MyLibColors.TextMuted, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        }

        Spacer(Modifier.height(14.dp))

        // Primary Transport Row: ⏮  -30s  -15s  ▶/⏸  +15s  +30s  ⏭ (Identical to MyLibrary Web)
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            TransportSmallButton(label = null, icon = Icons.Rounded.SkipPrevious, desc = "Prev Chapter") {
                controller.prevChapter()
            }
            TransportSmallButton(label = "-30s", icon = null, desc = "Rewind 30s") {
                controller.seekRelative(-30)
            }
            TransportSmallButton(label = "-15s", icon = null, desc = "Rewind 15s") {
                controller.seekRelative(-15)
            }
            Box(
                modifier = Modifier
                    .size(64.dp)
                    .clip(CircleShape)
                    .background(Brush.linearGradient(listOf(MyLibColors.PurplePrimary, MyLibColors.SkyAccent)))
                    .clickable { controller.togglePlayPause() },
                contentAlignment = Alignment.Center,
            ) {
                if (playerState.isBuffering) {
                    CircularProgressIndicator(color = Color.White, strokeWidth = 3.dp, modifier = Modifier.size(28.dp))
                } else {
                    Icon(
                        imageVector = if (playerState.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                        contentDescription = "Play/Pause",
                        tint = Color.White,
                        modifier = Modifier.size(36.dp),
                    )
                }
            }
            TransportSmallButton(label = "+15s", icon = null, desc = "Forward 15s") {
                controller.seekRelative(15)
            }
            TransportSmallButton(label = "+30s", icon = null, desc = "Forward 30s") {
                controller.seekRelative(30)
            }
            TransportSmallButton(label = null, icon = Icons.Rounded.SkipNext, desc = "Next Chapter") {
                controller.nextChapter()
            }
        }

        Spacer(Modifier.height(22.dp))

        // Utility Controls Row 1: Playback Speed, Sleep Timer, Quick Bookmark
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Speed Dropdown Button
            Box(modifier = Modifier.weight(1f)) {
                OutlinedButton(
                    onClick = { showSpeedMenu = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
                ) {
                    Icon(Icons.Rounded.Speed, contentDescription = null, tint = MyLibColors.TextPrimary, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("${playerState.playbackRate}x", color = MyLibColors.TextPrimary, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                }
                DropdownMenu(
                    expanded = showSpeedMenu,
                    onDismissRequest = { showSpeedMenu = false },
                ) {
                    controller.supportedSpeeds.forEach { spd ->
                        DropdownMenuItem(
                            text = {
                                Text(
                                    text = "${spd}x",
                                    fontWeight = if (spd == playerState.playbackRate) FontWeight.Bold else FontWeight.Normal,
                                    color = if (spd == playerState.playbackRate) MyLibColors.PurpleLight else MyLibColors.TextPrimary,
                                )
                            },
                            onClick = {
                                controller.setPlaybackRate(spd)
                                showSpeedMenu = false
                            },
                        )
                    }
                }
            }

            // Sleep Timer Button
            OutlinedButton(
                onClick = { showSleepSheet = true },
                modifier = Modifier.weight(1.25f),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
            ) {
                Icon(Icons.Rounded.Bedtime, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                val slLabel = when (playerState.sleepTimer.mode) {
                    SleepTimerMode.MINUTES -> formatHms(playerState.sleepTimer.remainingSec.toDouble())
                    SleepTimerMode.END_OF_CHAPTER -> "End Ch."
                    SleepTimerMode.OFF -> "Sleep"
                }
                Text(slLabel, color = MyLibColors.PurpleSoft, fontWeight = FontWeight.Bold, fontSize = 13.sp, maxLines = 1)
            }

            // Quick Bookmark Button
            OutlinedButton(
                onClick = { controller.addManualBookmark("Quick Bookmark") },
                modifier = Modifier.weight(1.25f),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
            ) {
                Icon(Icons.Rounded.BookmarkAdd, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text("Bookmark", color = MyLibColors.SkyLight, fontWeight = FontWeight.Bold, fontSize = 13.sp, maxLines = 1)
            }
        }

        Spacer(Modifier.height(10.dp))

        // Utility Controls Row 2: Bookmarks Drawer & Chapters Drawer
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FilledTonalButton(
                onClick = { showBookmarksSheet = true },
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.filledTonalButtonColors(containerColor = MyLibColors.BgCard),
            ) {
                Icon(Icons.Rounded.Bookmarks, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Pins (${playerState.bookmarks.size})", color = MyLibColors.TextPrimary, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
            }
            FilledTonalButton(
                onClick = { showChaptersSheet = true },
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.filledTonalButtonColors(containerColor = MyLibColors.BgCard),
            ) {
                Icon(Icons.Rounded.FormatListNumbered, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Chapters (${book.chapters.size})", color = MyLibColors.TextPrimary, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
            }
        }

        Spacer(Modifier.height(12.dp))

        // Live Save & WebDAV Status Pill
        Text(
            text = playerState.saveStatusText,
            color = MyLibColors.Emerald,
            fontSize = 11.sp,
            textAlign = TextAlign.Center,
        )
        Text(
            text = "WebDAV Key: ${book.webdavKey}.json",
            color = MyLibColors.TextMuted,
            fontSize = 10.sp,
            fontFamily = FontFamily.Monospace,
        )
    }

    if (showSleepSheet) {
        SleepTimerSheet(
            sleepTimer = playerState.sleepTimer,
            shakeEnabled = shakeEnabled,
            shakeExtendMinutes = shakeExtendMinutes,
            onToggleShake = onToggleShake,
            onDismiss = { showSleepSheet = false },
            onSetMinutes = { controller.setSleepTimerMinutes(it) },
            onSetEndOfChapter = { controller.setSleepTimerEndOfChapter() },
            onExtend10m = { controller.extendSleepTimer(shakeExtendMinutes) },
            onCancelTimer = { controller.cancelSleepTimer() },
        )
    }

    if (showBookmarksSheet) {
        BookmarksSheet(
            bookmarks = playerState.bookmarks,
            saveStatusText = playerState.saveStatusText,
            webDavStatus = webDavStatus,
            onDismiss = { showBookmarksSheet = false },
            onAddBookmark = { controller.addManualBookmark(it) },
            onJumpToBookmark = { pin -> controller.jumpToChapter(pin.chapterIndex, pin.positionSec, true) },
            onDeleteBookmark = { controller.deleteBookmark(it) },
            onSyncNow = onSyncBookmarksNow,
        )
    }

    if (showChaptersSheet) {
        ChaptersSheet(
            chapters = book.chapters,
            activeIndex = playerState.chapterIndex,
            totalDurationSec = playerState.totalDurationSec,
            companionPdfs = book.companionPdfs,
            onDismiss = { showChaptersSheet = false },
            onSelectChapter = { idx -> controller.jumpToChapter(idx, 0.0, true) },
            onOpenPdf = onOpenPdf,
        )
    }
}

@Composable
private fun TransportSmallButton(
    label: String?,
    icon: androidx.compose.ui.graphics.vector.ImageVector?,
    desc: String,
    onClick: () -> Unit,
) {
    Box(
        modifier = Modifier
            .height(42.dp)
            .widthIn(min = 42.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(MyLibColors.BgCard)
            .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(10.dp))
            .clickable { onClick() }
            .padding(horizontal = 6.dp),
        contentAlignment = Alignment.Center,
    ) {
        if (icon != null) {
            Icon(icon, contentDescription = desc, tint = MyLibColors.TextSecondary, modifier = Modifier.size(22.dp))
        } else if (label != null) {
            Text(label, color = MyLibColors.TextSecondary, fontSize = 12.sp, fontWeight = FontWeight.Bold)
        }
    }
}
