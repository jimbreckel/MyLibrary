package com.mylibrary.audiobook.ui

import androidx.compose.animation.Crossfade
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.Undo
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import kotlinx.coroutines.launch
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
import androidx.compose.ui.window.Dialog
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
    onToggleInteresting: (Audiobook) -> Unit,
    onCollapse: () -> Unit,
    onSyncBookmarksNow: () -> Unit,
    onOpenPdf: (CompanionPdf) -> Unit,
    onRefreshBookSync: () -> Unit = {},
    onRunBookSync: (String) -> Unit = {},
    onRevertBookSync: (Int) -> Unit = {},
    linkSearchResults: EbookLinkSearchResult? = null,
    linkSearchLoading: Boolean = false,
    onSearchEbooksForLink: (String) -> Unit = {},
    onSetBookEbookLink: (String, String, String, String) -> Unit = { _, _, _, _ -> },
    onDeleteBookEbookLink: () -> Unit = {},
    onAutoDetectBookEbookLink: () -> Unit = {},
    readToMeConverting: ReadToMeJob? = null,
    readToMeWaitingCount: Int = 0,
    onOpenReadToMeQueue: () -> Unit = {},
    showMoonSync: Boolean = true,
    showReadToMe: Boolean = true,
    showCarBedsideMode: Boolean = true,
    showSceneIllustrations: Boolean = true,
    onDeleteDownloadOnly: ((Audiobook) -> Unit)? = null,
    onRemoveFromPhone: ((Audiobook) -> Unit)? = null,
) {
    val book = playerState.currentBook ?: return
    var showSleepSheet by remember { mutableStateOf(false) }
    var showBookmarksSheet by remember { mutableStateOf(false) }
    var showChaptersSheet by remember { mutableStateOf(false) }
    var showAudioSheet by remember { mutableStateOf(false) }
    var showBookSyncSheet by remember { mutableStateOf(false) }
    var showSpeedMenu by remember { mutableStateOf(false) }
    var showTopMoreMenu by remember { mutableStateOf(false) }
    var showConfirmRemoveDialog by remember { mutableStateOf(false) }
    var carBedsideMode by remember { mutableStateOf(false) }
    var preferSceneArt by remember(book.id) { mutableStateOf(true) }
    var showSceneLightbox by remember { mutableStateOf(false) }
    var lightboxSceneId by remember(book.id) { mutableStateOf<String?>(null) }

    val unlockedScenes = remember(
        book.sceneIllustrations,
        playerState.chapterIndex,
        playerState.positionSec,
        playerState.totalElapsedSec,
        playerState.totalDurationSec,
        showSceneIllustrations,
    ) {
        if (!showSceneIllustrations || book.sceneIllustrations.isEmpty()) {
            emptyList()
        } else {
            val useGlobalSec = playerState.totalDurationSec > 0.0 &&
                book.sceneIllustrations.any { it.totalElapsedSec > 0.0 }
            book.sceneIllustrations.filter { sc ->
                if (useGlobalSec && sc.totalElapsedSec > 0.0) {
                    sc.totalElapsedSec <= playerState.totalElapsedSec + 1.0
                } else {
                    sc.chapterIndex < playerState.chapterIndex ||
                        (sc.chapterIndex == playerState.chapterIndex && sc.positionSec <= playerState.positionSec + 1.0)
                }
            }
        }
    }
    val activeScene = unlockedScenes.lastOrNull()
    val firstSceneHint = remember(book.sceneIllustrations, book.chapters) {
        val first = book.sceneIllustrations.firstOrNull() ?: return@remember null
        if (book.chapters.size > 1 && first.chapterIndex == 0 && first.totalElapsedSec > (book.chapters.first().durationSec + 1.0)) {
            var rem = first.totalElapsedSec
            var chIdx = 0
            for (i in book.chapters.indices) {
                val dur = book.chapters[i].durationSec.coerceAtLeast(0.0)
                if (rem <= dur || i == book.chapters.lastIndex) {
                    chIdx = i
                    break
                }
                rem -= dur
            }
            "Ch. ${chIdx + 1} (${formatHms(rem.coerceAtLeast(0.0))})"
        } else {
            "Ch. ${first.chapterIndex + 1} (${formatHms(first.positionSec)})"
        }
    }
    val displayedArtUrl = if (preferSceneArt && activeScene != null) activeScene.imageUrl else book.coverUrl

    var isScrubbing by remember(book.id, playerState.chapterIndex) { mutableStateOf(false) }
    var scrubValueSec by remember(book.id, playerState.chapterIndex) { mutableStateOf(0f) }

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
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                    IconButton(onClick = { onToggleInteresting(book) }) {
                        Icon(
                            imageVector = if (book.isInteresting) Icons.Rounded.Star else Icons.Rounded.StarBorder,
                            contentDescription = if (book.isInteresting) "Remove Interesting" else "Mark Interesting",
                            tint = if (book.isInteresting) Color(0xFFFBBF24) else MyLibColors.TextPrimary,
                        )
                    }
                }
                if (showCarBedsideMode) {
                    IconButton(onClick = { carBedsideMode = !carBedsideMode }) {
                        Icon(
                            imageVector = if (carBedsideMode) Icons.Rounded.FullscreenExit else Icons.Rounded.DirectionsCar,
                            contentDescription = if (carBedsideMode) "Exit Car / Bedside Mode" else "Car / Bedside Mode",
                            tint = if (carBedsideMode) MyLibColors.Emerald else MyLibColors.TextPrimary,
                        )
                    }
                }
                IconButton(onClick = { showChaptersSheet = true }) {
                    Icon(Icons.Rounded.FormatListNumbered, contentDescription = "Chapters", tint = MyLibColors.TextPrimary)
                }
                if (onRemoveFromPhone != null) {
                    Box {
                        IconButton(onClick = { showTopMoreMenu = true }) {
                            Icon(Icons.Rounded.MoreVert, contentDescription = "More Options", tint = MyLibColors.TextPrimary)
                        }
                        DropdownMenu(expanded = showTopMoreMenu, onDismissRequest = { showTopMoreMenu = false }) {
                            if (book.isDownloaded && book.source != AudiobookSource.LOCAL_DOWNLOADS && onDeleteDownloadOnly != null) {
                                DropdownMenuItem(
                                    text = { Text("Delete Offline Download Only") },
                                    leadingIcon = { Icon(Icons.Rounded.CloudOff, contentDescription = null) },
                                    onClick = {
                                        showTopMoreMenu = false
                                        onDeleteDownloadOnly(book)
                                    },
                                )
                            }
                            DropdownMenuItem(
                                text = { Text("Remove from This Phone", color = MyLibColors.Rose, fontWeight = FontWeight.Bold) },
                                leadingIcon = { Icon(Icons.Rounded.DeleteOutline, contentDescription = null, tint = MyLibColors.Rose) },
                                onClick = {
                                    showTopMoreMenu = false
                                    showConfirmRemoveDialog = true
                                },
                            )
                        }
                    }
                }
            }
        }

        if (showCarBedsideMode && carBedsideMode) {
            CarBedsidePlayerBody(
                book = book,
                playerState = playerState,
                shakeExtendMinutes = shakeExtendMinutes,
                onTogglePlay = { controller.togglePlayPause() },
                onRewind30 = { controller.seekRelative(-30) },
                onForward30 = { controller.seekRelative(30) },
                onBookmark = { controller.addManualBookmark("Bookmark") },
                onSleepTap = {
                    if (playerState.sleepTimer.mode == SleepTimerMode.MINUTES) {
                        controller.extendSleepTimer(shakeExtendMinutes)
                    } else {
                        showSleepSheet = true
                    }
                },
                onUndoJump = { controller.undoLastJump() },
                onExitCarMode = { carBedsideMode = false },
            )
        } else {

        Spacer(Modifier.height(14.dp))

        // Large Cover Art / Synchronized AI Scene Illustration Crossfade
        Crossfade(targetState = displayedArtUrl, label = "cover_scene_art") { artUrl ->
            AudiobookCover(
                coverUrl = artUrl,
                title = activeScene?.caption?.ifBlank { book.title } ?: book.title,
                modifier = Modifier
                    .size(230.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .clickable(enabled = activeScene != null && showSceneIllustrations) {
                        lightboxSceneId = activeScene?.id
                        showSceneLightbox = true
                    },
            )
        }
        if (showSceneIllustrations && book.sceneIllustrations.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            if (activeScene != null) {
                val totalSc = book.sceneIllustrations.size
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    if (preferSceneArt && activeScene.caption.isNotBlank()) {
                        Text(
                            text = activeScene.caption,
                            color = MyLibColors.TextSecondary,
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false),
                        )
                    }
                    AssistChip(
                        onClick = { preferSceneArt = !preferSceneArt },
                        label = {
                            Text(
                                text = if (preferSceneArt) {
                                    "🎨 Scene #${activeScene.order}/$totalSc • Cover"
                                } else {
                                    "📕 Cover • Scene #${activeScene.order}/$totalSc"
                                },
                                fontSize = 10.sp,
                            )
                        },
                    )
                }
            } else {
                Surface(
                    color = MyLibColors.PurplePrimary.copy(alpha = 0.18f),
                    shape = RoundedCornerShape(999.dp),
                    border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.PurpleLight.copy(alpha = 0.45f)),
                ) {
                    Text(
                        text = buildString {
                            append("🎨 ${book.sceneIllustrations.size} Scene Illustrations Ready")
                            if (!firstSceneHint.isNullOrBlank()) append(" • First at $firstSceneHint")
                        },
                        color = MyLibColors.PurpleSoft,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                    )
                }
            }
        }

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
            text = if (playerState.isAtEndOfBook) {
                "✓ End of Book • 100.0% (${formatHms(playerState.totalDurationSec)})"
            } else {
                "${String.format("%.1f%%", playerState.overallProgressPct)} of book (${formatHms(playerState.totalElapsedSec)} / ${formatHms(playerState.totalDurationSec)})"
            },
            color = if (playerState.isAtEndOfBook) MyLibColors.Emerald else MyLibColors.TextMuted,
            fontSize = 12.sp,
            fontWeight = if (playerState.isAtEndOfBook) FontWeight.Bold else FontWeight.Normal,
            fontFamily = FontFamily.Monospace,
        )

        // Prominent "At End of Book" Banner with 1-tap Restart / Replay Final Chapter
        if (playerState.isAtEndOfBook) {
            Spacer(Modifier.height(10.dp))
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(14.dp))
                    .background(MyLibColors.Emerald.copy(alpha = 0.16f))
                    .border(1.dp, MyLibColors.Emerald.copy(alpha = 0.65f), RoundedCornerShape(14.dp))
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.CheckCircle,
                        contentDescription = "End of Book",
                        tint = MyLibColors.Emerald,
                        modifier = Modifier.size(18.dp),
                    )
                    Text(
                        text = "At End of Book (Ch. ${book.chapters.size}/${book.chapters.size})",
                        color = MyLibColors.TextPrimary,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.ExtraBold,
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(
                        onClick = { controller.restartBook(autoPlay = false) },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.Emerald),
                    ) {
                        Icon(Icons.Rounded.Replay, contentDescription = null, tint = Color.Black, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("Restart Ch. 1", color = Color.Black, fontSize = 12.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1)
                    }
                    OutlinedButton(
                        onClick = { controller.replayCurrentChapter(autoPlay = false) },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                    ) {
                        Text(
                            text = "Replay Ch. ${playerState.chapterIndex + 1}",
                            color = MyLibColors.SkyLight,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                        )
                    }
                }
            }
        }

        // Automatic "Moon+ Reader is Ahead" Sync Prompt Banner
        val bmSync = playerState.bookmarkSync
        if (showMoonSync && bmSync != null && bmSync.hasPair && bmSync.moonIsAhead && !playerState.moonAheadDismissed) {
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(MyLibColors.Emerald.copy(alpha = 0.18f))
                    .border(1.dp, MyLibColors.Emerald.copy(alpha = 0.55f), RoundedCornerShape(12.dp))
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = "📖 Moon+ is ahead (${String.format("%.1f%%", bmSync.ebookPct)})",
                    color = MyLibColors.TextPrimary,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = { onRunBookSync("furthest") },
                    enabled = !playerState.bookmarkSyncBusy,
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                ) {
                    if (playerState.bookmarkSyncBusy) {
                        CircularProgressIndicator(color = MyLibColors.Emerald, strokeWidth = 2.dp, modifier = Modifier.size(13.dp))
                        Spacer(Modifier.width(5.dp))
                        Text("Syncing...", color = MyLibColors.Emerald, fontWeight = FontWeight.ExtraBold, fontSize = 11.sp)
                    } else {
                        Text("Sync Furthest", color = MyLibColors.Emerald, fontWeight = FontWeight.ExtraBold, fontSize = 11.sp)
                    }
                }
                TextButton(
                    onClick = { onRefreshBookSync(); showBookSyncSheet = true },
                    contentPadding = PaddingValues(horizontal = 6.dp, vertical = 2.dp),
                ) {
                    Text("Options", color = MyLibColors.SkyLight, fontWeight = FontWeight.Bold, fontSize = 11.sp)
                }
                IconButton(
                    onClick = { controller.dismissMoonAheadBanner() },
                    modifier = Modifier.size(24.dp),
                ) {
                    Icon(Icons.Rounded.Close, contentDescription = "Dismiss", tint = MyLibColors.TextMuted, modifier = Modifier.size(16.dp))
                }
            }
        }

        // Inline Sync Result / Error Banner right on Now Playing (visible even when Options sheet is closed!)
        if (!playerState.bookmarkSyncFeedback.isNullOrBlank()) {
            Spacer(Modifier.height(8.dp))
            val fbColor = if (playerState.bookmarkSyncFeedbackIsError) Color(0xFFFBBF24) else MyLibColors.Emerald
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(fbColor.copy(alpha = 0.16f))
                    .border(1.dp, fbColor.copy(alpha = 0.6f), RoundedCornerShape(10.dp))
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = if (playerState.bookmarkSyncFeedbackIsError) Icons.Rounded.Info else Icons.Rounded.CheckCircle,
                    contentDescription = null,
                    tint = fbColor,
                    modifier = Modifier.size(16.dp),
                )
                Text(
                    text = playerState.bookmarkSyncFeedback,
                    color = MyLibColors.TextPrimary,
                    fontSize = 11.sp,
                    lineHeight = 15.sp,
                    modifier = Modifier.weight(1f),
                )
                IconButton(
                    onClick = { controller.setBookmarkSyncFeedback(null, false) },
                    modifier = Modifier.size(22.dp),
                ) {
                    Icon(Icons.Rounded.Close, contentDescription = "Dismiss", tint = MyLibColors.TextMuted, modifier = Modifier.size(15.dp))
                }
            }
        }

        // Active Chapter Transition Pause Countdown Banner
        if (playerState.chapterPauseRemainingSec > 0) {
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(MyLibColors.SkyAccent.copy(alpha = 0.18f))
                    .border(1.dp, MyLibColors.SkyAccent.copy(alpha = 0.6f), RoundedCornerShape(12.dp))
                    .padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = "⏸ Next chapter in ${playerState.chapterPauseRemainingSec}s",
                    color = MyLibColors.SkyLight,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = { controller.togglePlayPause() },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                ) {
                    Text("Play Now", color = MyLibColors.Emerald, fontWeight = FontWeight.ExtraBold, fontSize = 12.sp)
                }
                TextButton(
                    onClick = { controller.stayPausedDuringChapterGap() },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                ) {
                    Text("Stay Paused", color = MyLibColors.TextSecondary, fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                }
            }
        }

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

        // Accidental-Scrub Protection ("Undo Jump") Banner
        val undoSnap = playerState.undoJump
        if (undoSnap != null) {
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(MyLibColors.SkyAccent.copy(alpha = 0.16f))
                    .border(1.dp, MyLibColors.SkyAccent.copy(alpha = 0.55f), RoundedCornerShape(12.dp))
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = "Jumped from Ch.${undoSnap.chapterIndex + 1} @ ${formatHms(undoSnap.positionSec)}",
                    color = MyLibColors.SkyLight,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(8.dp))
                TextButton(
                    onClick = { controller.undoLastJump() },
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp),
                ) {
                    Text("UNDO", color = MyLibColors.Emerald, fontWeight = FontWeight.ExtraBold, fontSize = 12.sp)
                }
                IconButton(
                    onClick = { controller.dismissUndoJump() },
                    modifier = Modifier.size(26.dp),
                ) {
                    Icon(Icons.Rounded.Close, contentDescription = "Dismiss", tint = MyLibColors.TextMuted, modifier = Modifier.size(16.dp))
                }
            }
        }

        Spacer(Modifier.height(14.dp))

        // Chapter Scrubber
        Slider(
            value = displayPosSec.toFloat().coerceIn(0f, chapterDurSec.toFloat()),
            onValueChange = {
                isScrubbing = true
                scrubValueSec = it
            },
            onValueChangeFinished = {
                controller.seekToSec(scrubValueSec.toDouble())
                isScrubbing = false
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
                        imageVector = when {
                            playerState.isPlaying -> Icons.Rounded.Pause
                            playerState.isAtEndOfBook -> Icons.Rounded.Replay
                            else -> Icons.Rounded.PlayArrow
                        },
                        contentDescription = if (playerState.isAtEndOfBook) "Restart Book" else "Play/Pause",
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
                onClick = { controller.addManualBookmark("Bookmark") },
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

        // Utility Controls Row 2: Bookmarks Drawer (Last 10), Audio Boost & Chapters Drawer
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FilledTonalButton(
                onClick = { showBookmarksSheet = true },
                modifier = Modifier.weight(1.2f),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
                colors = ButtonDefaults.filledTonalButtonColors(containerColor = MyLibColors.BgCard),
            ) {
                Icon(Icons.Rounded.Bookmarks, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text(
                    text = "Bookmarks (${playerState.bookmarks.size}/$MAX_BOOKMARKS_PER_BOOK)",
                    color = MyLibColors.TextPrimary,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
            }
            FilledTonalButton(
                onClick = { showAudioSheet = true },
                modifier = Modifier.weight(0.85f),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
                colors = ButtonDefaults.filledTonalButtonColors(
                    containerColor = if (playerState.volumeBoostDb > 0 || playerState.skipSilence)
                        MyLibColors.SkyAccent.copy(alpha = 0.22f) else MyLibColors.BgCard
                ),
            ) {
                Icon(
                    Icons.Rounded.GraphicEq,
                    contentDescription = null,
                    tint = if (playerState.volumeBoostDb > 0 || playerState.skipSilence) MyLibColors.Emerald else MyLibColors.SkyAccent,
                    modifier = Modifier.size(16.dp),
                )
                Spacer(Modifier.width(4.dp))
                val audioLabel = when {
                    playerState.volumeBoostDb > 0 -> "+${playerState.volumeBoostDb}dB"
                    playerState.skipSilence -> "Trim"
                    playerState.chapterPauseSeconds > 0 -> "Audio • ${playerState.chapterPauseSeconds}s"
                    else -> "Audio"
                }
                Text(audioLabel, color = MyLibColors.TextPrimary, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
            }
            FilledTonalButton(
                onClick = { showChaptersSheet = true },
                modifier = Modifier.weight(0.95f),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
                colors = ButtonDefaults.filledTonalButtonColors(containerColor = MyLibColors.BgCard),
            ) {
                Icon(Icons.Rounded.FormatListNumbered, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text("Ch. (${book.chapters.size})", color = MyLibColors.TextPrimary, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
            }
        }

        if (showMoonSync && book.source != AudiobookSource.LOCAL_DOWNLOADS) {
            Spacer(Modifier.height(8.dp))
            val bSync = playerState.bookmarkSync
            OutlinedButton(
                onClick = { onRefreshBookSync(); showBookSyncSheet = true },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
                border = androidx.compose.foundation.BorderStroke(
                    1.dp,
                    if (bSync?.moonIsAhead == true) MyLibColors.Emerald else MyLibColors.Emerald.copy(alpha = 0.55f),
                ),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 9.dp),
            ) {
                Icon(Icons.Rounded.Sync, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(17.dp))
                Spacer(Modifier.width(6.dp))
                val syncBtnTxt = when {
                    bSync?.hasPair == true && bSync.moonIsAhead ->
                        "Sync Ebook (Moon+ ${String.format("%.1f%%", bSync.ebookPct)} ahead of Audio ${String.format("%.1f%%", bSync.audioPct)})"
                    bSync?.hasPair == true && bSync.hasEbookPo ->
                        "Sync Audio (${String.format("%.1f%%", bSync.audioPct)}) ↔ Moon+ (${String.format("%.1f%%", bSync.ebookPct)})"
                    else ->
                        "Sync Audio ↔ Moon+ Ebook Bookmark"
                }
                Text(syncBtnTxt, color = MyLibColors.Emerald, fontSize = 12.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }

        // Inline Recent Bookmarks Card (most recent first, tap any to jump)
        if (playerState.bookmarks.isNotEmpty()) {
            Spacer(Modifier.height(14.dp))
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(14.dp))
                    .background(MyLibColors.BgCard.copy(alpha = 0.85f))
                    .border(1.dp, MyLibColors.SkyAccent.copy(alpha = 0.25f), RoundedCornerShape(14.dp))
                    .padding(horizontal = 12.dp, vertical = 10.dp),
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
                    ) {
                        Icon(Icons.Rounded.History, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(16.dp))
                        Text(
                            text = "Recent Bookmarks (${playerState.bookmarks.size}/$MAX_BOOKMARKS_PER_BOOK)",
                            color = MyLibColors.TextPrimary,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                    Text(
                        text = if (playerState.bookmarks.size > 3) "View All →" else "Manage",
                        color = MyLibColors.SkyLight,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier
                            .clip(RoundedCornerShape(6.dp))
                            .clickable { showBookmarksSheet = true }
                            .padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }

                playerState.bookmarks.take(3).forEachIndexed { idx, pin ->
                    val posSummary = buildString {
                        append("Ch.${pin.chapterIndex + 1} @ ${formatHms(pin.positionSec)}")
                        if (pin.progressPct > 0.0) {
                            append(" • ${String.format("%.1f%%", pin.progressPct)}")
                        }
                    }
                    val dateStr = formatBookmarkDateTime(pin.createdAt)
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(10.dp))
                            .background(MyLibColors.BgSurface.copy(alpha = 0.85f))
                            .border(
                                1.dp,
                                if (idx == 0) MyLibColors.SkyAccent.copy(alpha = 0.45f) else MyLibColors.BorderSubtle,
                                RoundedCornerShape(10.dp),
                            )
                            .clickable { controller.jumpToBookmark(pin) }
                            .padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Box(
                            modifier = Modifier
                                .size(24.dp)
                                .clip(CircleShape)
                                .background(if (idx == 0) MyLibColors.SkyAccent.copy(alpha = 0.22f) else MyLibColors.BgCard),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                text = "${idx + 1}",
                                color = if (idx == 0) MyLibColors.SkyLight else MyLibColors.TextMuted,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.ExtraBold,
                            )
                        }
                        Column(modifier = Modifier.weight(1f)) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Text(
                                    text = posSummary,
                                    color = MyLibColors.Emerald,
                                    fontFamily = FontFamily.Monospace,
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                if (pin.label.isNotBlank() && pin.label != "Bookmark" && pin.label != "Quick Bookmark") {
                                    Text(
                                        text = pin.label,
                                        color = MyLibColors.SkyLight,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f, fill = false),
                                    )
                                }
                            }
                            Text(
                                text = buildString {
                                    if (dateStr.isNotBlank()) append(dateStr)
                                    if (pin.chapterTitle.isNotBlank()) {
                                        if (isNotEmpty()) append(" • ")
                                        append(pin.chapterTitle)
                                    }
                                },
                                color = MyLibColors.TextMuted,
                                fontSize = 11.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        Icon(
                            imageVector = Icons.Rounded.PlayArrow,
                            contentDescription = "Jump to bookmark",
                            tint = MyLibColors.SkyAccent,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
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
        if (showReadToMe && readToMeConverting != null) {
            Spacer(Modifier.height(10.dp))
            ReadToMeProgressHintBar(
                queueState = readToMeConverting,
                waitingCount = readToMeWaitingCount,
                onClick = onOpenReadToMeQueue,
                modifier = Modifier.clip(RoundedCornerShape(10.dp)),
            )
        }
        } // end standard player body
    }

    if (showSceneLightbox && activeScene != null) {
        val lbList = unlockedScenes.ifEmpty { listOf(activeScene) }
        val curIdx = lbList.indexOfFirst { it.id == lightboxSceneId }.takeIf { it >= 0 } ?: lbList.lastIndex
        val viewedScene = lbList[curIdx]
        val uiScope = rememberCoroutineScope()
        var showRedoBox by remember(viewedScene.id) { mutableStateOf(false) }
        var redoPrompt by remember(viewedScene.id) { mutableStateOf("") }
        var confirmRemove by remember(viewedScene.id) { mutableStateOf(false) }
        var editBusy by remember { mutableStateOf(false) }
        var editStatus by remember(viewedScene.id) { mutableStateOf<String?>(null) }

        Dialog(onDismissRequest = { if (!editBusy) showSceneLightbox = false }) {
            Surface(
                color = MyLibColors.BgSurface,
                shape = RoundedCornerShape(16.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(
                    modifier = Modifier
                        .padding(14.dp)
                        .verticalScroll(rememberScrollState()),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    AudiobookCover(
                        coverUrl = if (preferSceneArt) viewedScene.imageUrl else book.coverUrl,
                        title = viewedScene.caption.ifBlank { book.title },
                        modifier = Modifier
                            .fillMaxWidth()
                            .aspectRatio(3f / 4f)
                            .clip(RoundedCornerShape(12.dp)),
                    )
                    Text(
                        text = if (preferSceneArt) {
                            "Scene #${viewedScene.order}/${book.sceneIllustrations.size}: ${viewedScene.caption}"
                        } else {
                            book.title
                        },
                        color = MyLibColors.TextPrimary,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        textAlign = TextAlign.Center,
                    )
                    if (preferSceneArt) {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            OutlinedButton(
                                onClick = {
                                    showRedoBox = !showRedoBox
                                    confirmRemove = false
                                    editStatus = null
                                },
                                enabled = !editBusy,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            ) {
                                Icon(Icons.Rounded.Edit, contentDescription = null, modifier = Modifier.size(14.dp), tint = MyLibColors.SkyLight)
                                Spacer(Modifier.width(4.dp))
                                Text("Redo / Prompt", fontSize = 11.sp, color = MyLibColors.SkyLight)
                            }
                            OutlinedButton(
                                onClick = {
                                    confirmRemove = !confirmRemove
                                    showRedoBox = false
                                    editStatus = null
                                },
                                enabled = !editBusy,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            ) {
                                Icon(Icons.Rounded.DeleteOutline, contentDescription = null, modifier = Modifier.size(14.dp), tint = Color(0xFFFDA4AF))
                                Spacer(Modifier.width(4.dp))
                                Text("Remove", fontSize = 11.sp, color = Color(0xFFFDA4AF))
                            }
                        }

                        if (showRedoBox) {
                            OutlinedTextField(
                                value = redoPrompt,
                                onValueChange = { redoPrompt = it },
                                enabled = !editBusy,
                                modifier = Modifier.fillMaxWidth(),
                                placeholder = {
                                    Text(
                                        "What should change? (e.g. 'It is Harold in the hospital room, not his daughter') — or leave blank to repaint",
                                        fontSize = 11.sp,
                                    )
                                },
                                textStyle = LocalTextStyle.current.copy(fontSize = 12.sp, color = MyLibColors.TextPrimary),
                                maxLines = 3,
                            )
                            Button(
                                onClick = {
                                    editBusy = true
                                    editStatus = if (redoPrompt.isNotBlank()) "Rewriting prompt & painting corrected scene…" else "Repainting scene…"
                                    uiScope.launch {
                                        val res = controller.redoSceneIllustration(viewedScene.id, redoPrompt)
                                        editBusy = false
                                        res.onSuccess { msg ->
                                            editStatus = msg
                                            showRedoBox = false
                                        }.onFailure { err ->
                                            editStatus = "Failed: ${err.message}"
                                        }
                                    }
                                },
                                enabled = !editBusy,
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(10.dp),
                            ) {
                                if (editBusy) {
                                    CircularProgressIndicator(modifier = Modifier.size(14.dp), strokeWidth = 2.dp, color = Color.White)
                                    Spacer(Modifier.width(6.dp))
                                    Text("Painting…", fontSize = 12.sp)
                                } else {
                                    Text("↻ Redo Illustration", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                        }

                        if (confirmRemove) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Button(
                                    onClick = {
                                        editBusy = true
                                        editStatus = "Removing scene & updating EPUB…"
                                        val removingId = viewedScene.id
                                        uiScope.launch {
                                            val res = controller.removeSceneIllustration(removingId)
                                            editBusy = false
                                            res.onSuccess { msg ->
                                                confirmRemove = false
                                                editStatus = msg
                                                if (unlockedScenes.size <= 1) showSceneLightbox = false
                                            }.onFailure { err ->
                                                editStatus = "Failed: ${err.message}"
                                            }
                                        }
                                    },
                                    enabled = !editBusy,
                                    modifier = Modifier.weight(1f),
                                    colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFE11D48)),
                                    shape = RoundedCornerShape(10.dp),
                                ) {
                                    Text("Confirm Remove", fontSize = 12.sp, color = Color.White, fontWeight = FontWeight.Bold)
                                }
                                OutlinedButton(
                                    onClick = { confirmRemove = false },
                                    enabled = !editBusy,
                                    modifier = Modifier.weight(1f),
                                    shape = RoundedCornerShape(10.dp),
                                ) {
                                    Text("Cancel", fontSize = 12.sp)
                                }
                            }
                        }

                        if (!editStatus.isNullOrBlank()) {
                            Text(
                                text = editStatus!!,
                                color = if (editStatus!!.startsWith("Failed")) Color(0xFFFDA4AF) else MyLibColors.Emerald,
                                fontSize = 11.sp,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        if (preferSceneArt && lbList.size > 1) {
                            TextButton(
                                onClick = { lightboxSceneId = lbList[(curIdx - 1).coerceAtLeast(0)].id },
                                enabled = curIdx > 0 && !editBusy,
                            ) {
                                Text("◀ Prev")
                            }
                        } else {
                            Spacer(Modifier.width(48.dp))
                        }
                        TextButton(onClick = { showSceneLightbox = false }, enabled = !editBusy) {
                            Text("Close", color = MyLibColors.SkyLight)
                        }
                        if (preferSceneArt && lbList.size > 1) {
                            TextButton(
                                onClick = { lightboxSceneId = lbList[(curIdx + 1).coerceAtMost(lbList.lastIndex)].id },
                                enabled = curIdx < lbList.lastIndex && !editBusy,
                            ) {
                                Text("Next ▶")
                            }
                        } else {
                            Spacer(Modifier.width(48.dp))
                        }
                    }
                }
            }
        }
    }

    if (showAudioSheet) {
        AudioEnhancementSheet(
            volumeBoostDb = playerState.volumeBoostDb,
            skipSilence = playerState.skipSilence,
            chapterPauseSeconds = playerState.chapterPauseSeconds,
            onDismiss = { showAudioSheet = false },
            onApply = { db, skip -> controller.setAudioEnhancements(db, skip) },
            onSetChapterPause = { sec -> controller.setChapterPauseSeconds(sec) },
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
            currentChapterIndex = playerState.chapterIndex,
            currentPositionSec = playerState.positionSec,
            currentOverallPct = playerState.overallProgressPct,
            saveStatusText = playerState.saveStatusText,
            webDavStatus = webDavStatus,
            onDismiss = { showBookmarksSheet = false },
            onAddBookmark = { controller.addManualBookmark(it) },
            onJumpToBookmark = { pin -> controller.jumpToBookmark(pin) },
            onDeleteBookmark = { controller.deleteBookmark(it) },
            onSyncNow = onSyncBookmarksNow,
            bookmarkSync = playerState.bookmarkSync,
            onOpenEbookSync = if (showMoonSync && book.source != AudiobookSource.LOCAL_DOWNLOADS) {
                { onRefreshBookSync(); showBookSyncSheet = true }
            } else null,
        )
    }

    if (showConfirmRemoveDialog && onRemoveFromPhone != null) {
        ConfirmRemoveFromPhoneDialog(
            book = book,
            onDismiss = { showConfirmRemoveDialog = false },
            onConfirmRemoveEntirely = {
                showConfirmRemoveDialog = false
                onCollapse()
                onRemoveFromPhone(book)
            },
            onDeleteDownloadOnly = if (book.isDownloaded && book.source != AudiobookSource.LOCAL_DOWNLOADS && onDeleteDownloadOnly != null) {
                { onDeleteDownloadOnly(book) }
            } else null,
        )
    }

    if (showChaptersSheet) {
        ChaptersSheet(
            chapters = book.chapters,
            activeIndex = playerState.chapterIndex,
            totalDurationSec = playerState.totalDurationSec,
            companionPdfs = book.companionPdfs,
            onDismiss = { showChaptersSheet = false },
            onSelectChapter = { idx -> controller.jumpToChapter(idx, 0.0, autoPlay = playerState.isPlaying) },
            onOpenPdf = onOpenPdf,
        )
    }

    if (showMoonSync && showBookSyncSheet) {
        BookmarkSyncSheet(
            bookTitle = book.title,
            syncStatus = playerState.bookmarkSync,
            busy = playerState.bookmarkSyncBusy,
            feedbackMessage = playerState.bookmarkSyncFeedback,
            feedbackIsError = playerState.bookmarkSyncFeedbackIsError,
            onDismiss = { showBookSyncSheet = false },
            onRefresh = onRefreshBookSync,
            onSync = onRunBookSync,
            onRevert = onRevertBookSync,
            onSyncWebDavAll = onSyncBookmarksNow,
            linkSearchResults = linkSearchResults,
            linkSearchLoading = linkSearchLoading,
            onSearchEbooks = onSearchEbooksForLink,
            onSetLink = onSetBookEbookLink,
            onDeleteLink = onDeleteBookEbookLink,
            onAutoLink = onAutoDetectBookEbookLink,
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

@Composable
private fun CarBedsidePlayerBody(
    book: Audiobook,
    playerState: PlayerUiState,
    shakeExtendMinutes: Int,
    onTogglePlay: () -> Unit,
    onRewind30: () -> Unit,
    onForward30: () -> Unit,
    onBookmark: () -> Unit,
    onSleepTap: () -> Unit,
    onUndoJump: () -> Unit,
    onExitCarMode: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 8.dp, bottom = 12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Surface(
            color = MyLibColors.Emerald.copy(alpha = 0.16f),
            shape = RoundedCornerShape(999.dp),
            border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.Emerald.copy(alpha = 0.5f)),
            modifier = Modifier.clickable { onExitCarMode() },
        ) {
            Text(
                text = "CAR / BEDSIDE MODE • TAP TO EXIT",
                color = MyLibColors.Emerald,
                fontSize = 11.sp,
                fontWeight = FontWeight.ExtraBold,
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 5.dp),
            )
        }

        Text(
            text = book.title,
            color = MyLibColors.TextPrimary,
            fontSize = 22.sp,
            fontWeight = FontWeight.ExtraBold,
            textAlign = TextAlign.Center,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            text = if (playerState.isAtEndOfBook) {
                "✓ AT END OF BOOK (100%)"
            } else {
                "Ch.${playerState.chapterIndex + 1} • ${formatHms(playerState.positionSec)} / ${formatHms(playerState.chapterDurationSec)} (${String.format("%.1f%%", playerState.overallProgressPct)})"
            },
            color = if (playerState.isAtEndOfBook) MyLibColors.Emerald else MyLibColors.SkyLight,
            fontSize = 15.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
        )

        if (playerState.undoJump != null) {
            Button(
                onClick = onUndoJump,
                modifier = Modifier.fillMaxWidth().height(52.dp),
                shape = RoundedCornerShape(14.dp),
                colors = ButtonDefaults.buttonColors(containerColor = MyLibColors.SkyAccent),
            ) {
                Icon(Icons.AutoMirrored.Rounded.Undo, contentDescription = null)
                Spacer(Modifier.width(8.dp))
                Text("UNDO JUMP", fontWeight = FontWeight.ExtraBold, fontSize = 16.sp)
            }
        }

        // Giant Play / Pause Target
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(148.dp)
                .clip(RoundedCornerShape(24.dp))
                .background(Brush.linearGradient(listOf(MyLibColors.PurplePrimary, MyLibColors.SkyAccent)))
                .clickable { onTogglePlay() },
            contentAlignment = Alignment.Center,
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(
                    imageVector = when {
                        playerState.isPlaying -> Icons.Rounded.Pause
                        playerState.isAtEndOfBook -> Icons.Rounded.Replay
                        else -> Icons.Rounded.PlayArrow
                    },
                    contentDescription = "Play/Pause",
                    tint = Color.White,
                    modifier = Modifier.size(72.dp),
                )
                Text(
                    text = when {
                        playerState.isPlaying -> "PAUSE"
                        playerState.isAtEndOfBook -> "RESTART BOOK"
                        else -> "PLAY"
                    },
                    color = Color.White,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.ExtraBold,
                )
            }
        }

        // Giant -30s / +30s Row
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .height(92.dp)
                    .clip(RoundedCornerShape(20.dp))
                    .background(MyLibColors.BgCard)
                    .border(1.5.dp, MyLibColors.SkyAccent.copy(alpha = 0.45f), RoundedCornerShape(20.dp))
                    .clickable { onRewind30() },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(Icons.Rounded.Replay30, contentDescription = "Rewind 30s", tint = MyLibColors.SkyLight, modifier = Modifier.size(34.dp))
                    Text("-30 SEC", color = MyLibColors.TextPrimary, fontSize = 16.sp, fontWeight = FontWeight.ExtraBold)
                }
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .height(92.dp)
                    .clip(RoundedCornerShape(20.dp))
                    .background(MyLibColors.BgCard)
                    .border(1.5.dp, MyLibColors.SkyAccent.copy(alpha = 0.45f), RoundedCornerShape(20.dp))
                    .clickable { onForward30() },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(Icons.Rounded.Forward30, contentDescription = "Forward 30s", tint = MyLibColors.SkyLight, modifier = Modifier.size(34.dp))
                    Text("+30 SEC", color = MyLibColors.TextPrimary, fontSize = 16.sp, fontWeight = FontWeight.ExtraBold)
                }
            }
        }

        // Giant Bookmark & Sleep +10m Row
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .height(82.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(MyLibColors.BgCard)
                    .border(1.5.dp, MyLibColors.Emerald.copy(alpha = 0.45f), RoundedCornerShape(18.dp))
                    .clickable { onBookmark() },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(Icons.Rounded.BookmarkAdd, contentDescription = "Bookmark", tint = MyLibColors.Emerald, modifier = Modifier.size(28.dp))
                    Text("BOOKMARK (${playerState.bookmarks.size}/10)", color = MyLibColors.TextPrimary, fontSize = 13.sp, fontWeight = FontWeight.ExtraBold)
                }
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .height(82.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(MyLibColors.BgCard)
                    .border(1.5.dp, MyLibColors.PurpleLight.copy(alpha = 0.55f), RoundedCornerShape(18.dp))
                    .clickable { onSleepTap() },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(Icons.Rounded.Bedtime, contentDescription = "Sleep Timer", tint = MyLibColors.PurpleLight, modifier = Modifier.size(28.dp))
                    val sText = when (playerState.sleepTimer.mode) {
                        SleepTimerMode.MINUTES -> "💤 ${formatHms(playerState.sleepTimer.remainingSec.toDouble())} (+${shakeExtendMinutes}m)"
                        SleepTimerMode.END_OF_CHAPTER -> "💤 END CH."
                        SleepTimerMode.OFF -> "SLEEP TIMER"
                    }
                    Text(sText, color = MyLibColors.PurpleSoft, fontSize = 13.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1)
                }
            }
        }

        Text(
            text = playerState.saveStatusText,
            color = MyLibColors.Emerald,
            fontSize = 12.sp,
            textAlign = TextAlign.Center,
        )
    }
}
