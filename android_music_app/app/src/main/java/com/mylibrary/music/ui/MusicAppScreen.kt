package com.mylibrary.music.ui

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
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.QueueMusic
import androidx.compose.material.icons.rounded.Album
import androidx.compose.material.icons.rounded.Clear
import androidx.compose.material.icons.rounded.CloudDone
import androidx.compose.material.icons.rounded.CloudDownload
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.DownloadDone
import androidx.compose.material.icons.rounded.GraphicEq
import androidx.compose.material.icons.rounded.LibraryBooks
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.MusicNote
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.PlaylistAdd
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Repeat
import androidx.compose.material.icons.rounded.RepeatOne
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.Shuffle
import androidx.compose.material.icons.rounded.SkipNext
import androidx.compose.material.icons.rounded.SkipPrevious
import androidx.compose.material.icons.rounded.SystemUpdate
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.Player
import coil.compose.AsyncImage
import com.mylibrary.music.BuildConfig
import com.mylibrary.music.data.MusicAlbum
import com.mylibrary.music.data.MusicTrack

private val BgDeep = Color(0xFF020617)
private val CardSlate = Color(0xFF0F172A)
private val CardHover = Color(0xFF1E293B)
private val AccentPink = Color(0xFFEC4899)
private val AccentViolet = Color(0xFF8B5CF6)
private val TextPrimary = Color(0xFFF8FAFC)
private val TextMuted = Color(0xFF94A3B8)

private fun formatMs(ms: Long): String {
    val totalSec = (ms.coerceAtLeast(0L) / 1000L).toInt()
    val m = totalSec / 60
    val s = totalSec % 60
    return "%d:%02d".format(m, s)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MusicAppScreen(viewModel: MusicViewModel) {
    val state by viewModel.uiState.collectAsState()
    val context = LocalContext.current
    val snackbarHostState = remember { SnackbarHostState() }

    var showNowPlayingSheet by remember { mutableStateOf(false) }
    var showQueueSheet by remember { mutableStateOf(false) }
    var confirmPromoteAlbum by remember { mutableStateOf<MusicAlbum?>(null) }

    LaunchedEffect(state.toastMessage) {
        val msg = state.toastMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            viewModel.clearToast()
        }
    }

    Scaffold(
        containerColor = BgDeep,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            Column {
                if (state.currentTrack != null) {
                    MiniPlayerBar(
                        track = state.currentTrack!!,
                        isPlaying = state.isPlaying,
                        positionMs = state.positionMs,
                        durationMs = state.durationMs,
                        onOpenFull = { showNowPlayingSheet = true },
                        onPlayPause = { viewModel.togglePlayPause() },
                        onNext = { viewModel.skipNext() },
                    )
                }
                NavigationBar(containerColor = CardSlate) {
                    NavigationBarItem(
                        selected = state.activeTab == MusicTab.SONGS,
                        onClick = { viewModel.selectTab(MusicTab.SONGS) },
                        icon = { Icon(Icons.Rounded.MusicNote, contentDescription = "Songs") },
                        label = { Text("Songs") },
                    )
                    NavigationBarItem(
                        selected = state.activeTab == MusicTab.ALBUMS,
                        onClick = { viewModel.selectTab(MusicTab.ALBUMS) },
                        icon = { Icon(Icons.Rounded.Album, contentDescription = "Albums") },
                        label = { Text("Albums") },
                    )
                    NavigationBarItem(
                        selected = state.activeTab == MusicTab.ARTISTS,
                        onClick = { viewModel.selectTab(MusicTab.ARTISTS) },
                        icon = { Icon(Icons.Rounded.Mic, contentDescription = "Artists") },
                        label = { Text("Artists") },
                    )
                    NavigationBarItem(
                        selected = state.activeTab == MusicTab.OFFLINE,
                        onClick = { viewModel.selectTab(MusicTab.OFFLINE) },
                        icon = { Icon(Icons.Rounded.DownloadDone, contentDescription = "Offline") },
                        label = { Text("Offline (${state.offlineTracks.size})") },
                    )
                    NavigationBarItem(
                        selected = state.activeTab == MusicTab.SETTINGS,
                        onClick = { viewModel.selectTab(MusicTab.SETTINGS) },
                        icon = { Icon(Icons.Rounded.Settings, contentDescription = "Settings") },
                        label = { Text("Settings") },
                    )
                }
            }
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .padding(horizontal = 12.dp)
        ) {
            // Top Jukebox Header
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(top = 10.dp, bottom = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "MyLibrary Music",
                        color = TextPrimary,
                        fontSize = 20.sp,
                        fontWeight = FontWeight.ExtraBold,
                    )
                    Text(
                        text = "${state.summary.totalTracks} songs • ${state.summary.totalAlbums} albums • On-demand",
                        color = TextMuted,
                        fontSize = 12.sp,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Button(
                        onClick = { viewModel.shuffleAll() },
                        colors = ButtonDefaults.buttonColors(containerColor = AccentPink),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    ) {
                        Icon(Icons.Rounded.Shuffle, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("Shuffle", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                    IconButton(onClick = { showQueueSheet = true }) {
                        Icon(Icons.AutoMirrored.Rounded.QueueMusic, contentDescription = "Up Next Queue", tint = TextPrimary)
                    }
                }
            }

            if (state.updateInfo?.isNewerThanInstalled == true && state.activeTab != MusicTab.SETTINGS) {
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(bottom = 8.dp)
                        .clickable { viewModel.selectTab(MusicTab.SETTINGS) },
                    colors = CardDefaults.cardColors(containerColor = Color(0xFF4C0519)),
                ) {
                    Row(
                        modifier = Modifier.padding(10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            "Update v${state.updateInfo!!.versionName} ready — tap to install",
                            color = Color(0xFFFBCFE8),
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                        )
                        Icon(Icons.Rounded.SystemUpdate, contentDescription = null, tint = AccentPink)
                    }
                }
            }

            if (state.activeTab != MusicTab.SETTINGS) {
                // Search Box
                OutlinedTextField(
                    value = state.searchQuery,
                    onValueChange = { viewModel.updateSearchQuery(it) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    placeholder = { Text("Search songs, artists, .zip albums, year…", fontSize = 13.sp) },
                    leadingIcon = { Icon(Icons.Rounded.Search, contentDescription = null) },
                    trailingIcon = {
                        if (state.searchQuery.isNotEmpty() || state.selectedArtist.isNotEmpty() || state.selectedGenre.isNotEmpty()) {
                            IconButton(onClick = { viewModel.clearAllFilters() }) {
                                Icon(Icons.Rounded.Clear, contentDescription = "Clear")
                            }
                        }
                    },
                    shape = RoundedCornerShape(12.dp),
                )

                // Genre & Active Filter Strip
                if (state.summary.genres.isNotEmpty() || state.selectedArtist.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState())
                            .padding(vertical = 6.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        if (state.selectedArtist.isNotEmpty()) {
                            FilterChip(
                                selected = true,
                                onClick = { viewModel.filterByArtist("") },
                                label = { Text("Artist: ${state.selectedArtist} ✕", fontSize = 11.sp) },
                            )
                        }
                        FilterChip(
                            selected = state.selectedGenre.isEmpty(),
                            onClick = { viewModel.filterByGenre("") },
                            label = { Text("All Genres", fontSize = 11.sp) },
                        )
                        state.summary.genres.take(20).forEach { g ->
                            FilterChip(
                                selected = state.selectedGenre.equals(g.name, ignoreCase = true),
                                onClick = { viewModel.filterByGenre(g.name) },
                                label = { Text("${g.name} (${g.count})", fontSize = 11.sp) },
                            )
                        }
                    }
                }
            }

            // Tab Content
            when (state.activeTab) {
                MusicTab.SONGS -> SongsTabContent(
                    state = state,
                    onPlayIndex = { idx -> viewModel.playTrackList(state.tracks, idx) },
                    onEnqueue = { viewModel.enqueueTrack(it) },
                    onToggleOffline = { viewModel.toggleOfflineTrack(it) },
                    onLoadMore = { if (state.tracksHasMore && !state.isLoading) viewModel.loadTracks(state.tracksPage + 1) },
                )

                MusicTab.ALBUMS -> AlbumsTabContent(
                    state = state,
                    onOpenAlbum = { viewModel.openAlbumDetail(it) },
                    onPlayAlbum = { alb, shuf -> viewModel.playAlbumById(alb.id, shuffle = shuf) },
                    onPromoteAlbum = { confirmPromoteAlbum = it },
                    onLoadMore = { if (state.albumsHasMore && !state.isLoading) viewModel.loadAlbums(state.albumsPage + 1) },
                )

                MusicTab.ARTISTS -> ArtistsTabContent(
                    state = state,
                    onSelectArtist = { viewModel.filterByArtist(it) },
                    onLoadMore = { if (state.artistsHasMore && !state.isLoading) viewModel.loadArtists(state.artistsPage + 1) },
                )

                MusicTab.OFFLINE -> OfflineTabContent(
                    state = state,
                    onPlayIndex = { idx -> viewModel.playTrackList(state.offlineTracks, idx) },
                    onRemoveOffline = { viewModel.toggleOfflineTrack(it) },
                    onClearAll = { viewModel.clearAllOfflineDownloads() },
                )

                MusicTab.SETTINGS -> SettingsTabContent(
                    state = state,
                    onSave = { viewModel.saveSettings(it) },
                    onRescan = { viewModel.rescanServerLibrary() },
                    onCheckUpdate = { viewModel.checkForUpdate(silent = false) },
                    onInstallUpdate = { viewModel.downloadAndInstallUpdate(context) },
                )
            }
        }
    }

    // Album Detail Bottom Sheet
    if (state.openAlbum != null) {
        val alb = state.openAlbum!!
        ModalBottomSheet(
            onDismissRequest = { viewModel.closeAlbumDetail() },
            containerColor = CardSlate,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    CoverArtworkBox(coverUrl = alb.coverUrl, modifier = Modifier.size(72.dp))
                    Column(modifier = Modifier.weight(1f)) {
                        Text(alb.title, color = TextPrimary, fontWeight = FontWeight.ExtraBold, fontSize = 17.sp, maxLines = 2)
                        Text(
                            "${alb.artist}${if (alb.year.isNotBlank()) " • ${alb.year}" else ""} • ${alb.tracksCount} tracks",
                            color = TextMuted,
                            fontSize = 12.sp,
                        )
                    }
                }
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                    Button(
                        onClick = {
                            if (state.openAlbumTracks.isNotEmpty()) viewModel.playTrackList(state.openAlbumTracks, 0)
                        },
                        colors = ButtonDefaults.buttonColors(containerColor = AccentPink),
                        modifier = Modifier.weight(1f),
                    ) {
                        Icon(Icons.Rounded.PlayArrow, contentDescription = null)
                        Spacer(Modifier.width(4.dp))
                        Text("Play Album")
                    }
                    OutlinedButton(
                        onClick = {
                            if (state.openAlbumTracks.isNotEmpty()) {
                                viewModel.playTrackList(state.openAlbumTracks.shuffled(), 0, shuffle = true)
                            }
                        },
                    ) {
                        Icon(Icons.Rounded.Shuffle, contentDescription = "Shuffle")
                    }
                    OutlinedButton(onClick = { viewModel.downloadEntireAlbumOffline(alb.id) }) {
                        Icon(Icons.Rounded.CloudDownload, contentDescription = "Download Album Offline")
                    }
                    if (alb.containerKind == "zip" || alb.containerKind == "folder") {
                        OutlinedButton(onClick = { confirmPromoteAlbum = alb }) {
                            Icon(Icons.Rounded.LibraryBooks, contentDescription = "Move to Audiobooks", tint = AccentViolet)
                        }
                    }
                }
                Spacer(Modifier.height(8.dp))
                if (state.isAlbumLoading) {
                    Box(Modifier.fillMaxWidth().padding(24.dp), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(color = AccentPink)
                    }
                } else {
                    LazyColumn(modifier = Modifier.height(360.dp)) {
                        itemsIndexed(state.openAlbumTracks, key = { _, t -> t.id }) { idx, tr ->
                            TrackRowItem(
                                track = tr,
                                isPlaying = state.currentTrack?.id == tr.id,
                                isOffline = tr.id in state.offlineIds,
                                isDownloading = tr.id in state.downloadingIds,
                                onClick = { viewModel.playTrackList(state.openAlbumTracks, idx) },
                                onEnqueue = { viewModel.enqueueTrack(tr) },
                                onToggleOffline = { viewModel.toggleOfflineTrack(tr) },
                            )
                        }
                    }
                }
            }
        }
    }

    // Full Now Playing Sheet
    if (showNowPlayingSheet && state.currentTrack != null) {
        val tr = state.currentTrack!!
        ModalBottomSheet(
            onDismissRequest = { showNowPlayingSheet = false },
            containerColor = CardSlate,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 24.dp, vertical = 12.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                CoverArtworkBox(
                    coverUrl = tr.coverUrl,
                    modifier = Modifier
                        .size(240.dp)
                        .clip(RoundedCornerShape(18.dp)),
                )
                Spacer(Modifier.height(16.dp))
                Text(tr.title, color = TextPrimary, fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, maxLines = 2)
                Text("${tr.artist} • ${tr.album}", color = TextMuted, fontSize = 14.sp, maxLines = 1)
                Spacer(Modifier.height(14.dp))

                val dur = state.durationMs.coerceAtLeast(1000L)
                var sliderPos by remember(state.positionMs) {
                    mutableFloatStateOf((state.positionMs.toFloat() / dur.toFloat()).coerceIn(0f, 1f))
                }
                Slider(
                    value = sliderPos,
                    onValueChange = { sliderPos = it },
                    onValueChangeFinished = { viewModel.seekToMs((sliderPos * dur).toLong()) },
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(formatMs(state.positionMs), color = TextMuted, fontSize = 12.sp)
                    Text(formatMs(state.durationMs), color = TextMuted, fontSize = 12.sp)
                }
                Spacer(Modifier.height(10.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceEvenly,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    IconButton(onClick = { viewModel.toggleShuffle() }) {
                        Icon(
                            Icons.Rounded.Shuffle,
                            contentDescription = "Shuffle",
                            tint = if (state.shuffleEnabled) AccentPink else TextMuted,
                        )
                    }
                    IconButton(onClick = { viewModel.skipPrev() }) {
                        Icon(Icons.Rounded.SkipPrevious, contentDescription = "Previous", tint = TextPrimary, modifier = Modifier.size(34.dp))
                    }
                    Surface(
                        shape = CircleShape,
                        color = AccentPink,
                        modifier = Modifier
                            .size(64.dp)
                            .clickable { viewModel.togglePlayPause() },
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(
                                if (state.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                                contentDescription = "Play/Pause",
                                tint = Color.White,
                                modifier = Modifier.size(36.dp),
                            )
                        }
                    }
                    IconButton(onClick = { viewModel.skipNext() }) {
                        Icon(Icons.Rounded.SkipNext, contentDescription = "Next", tint = TextPrimary, modifier = Modifier.size(34.dp))
                    }
                    IconButton(onClick = { viewModel.cycleRepeatMode() }) {
                        val repIcon = if (state.repeatMode == Player.REPEAT_MODE_ONE) Icons.Rounded.RepeatOne else Icons.Rounded.Repeat
                        Icon(
                            repIcon,
                            contentDescription = "Repeat",
                            tint = if (state.repeatMode != Player.REPEAT_MODE_OFF) AccentPink else TextMuted,
                        )
                    }
                }
                Spacer(Modifier.height(18.dp))
            }
        }
    }

    // Up Next Queue Sheet
    if (showQueueSheet) {
        ModalBottomSheet(
            onDismissRequest = { showQueueSheet = false },
            containerColor = CardSlate,
        ) {
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
                Text(
                    "Up Next Queue (${state.queue.size} songs)",
                    color = TextPrimary,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 17.sp,
                )
                Spacer(Modifier.height(8.dp))
                if (state.queue.isEmpty()) {
                    Text(
                        "Queue is empty — tap any song or Shuffle to start playing.",
                        color = TextMuted,
                        modifier = Modifier.padding(vertical = 24.dp),
                    )
                } else {
                    LazyColumn(modifier = Modifier.height(400.dp)) {
                        itemsIndexed(state.queue, key = { idx, t -> "${idx}_${t.id}" }) { idx, tr ->
                            TrackRowItem(
                                track = tr,
                                isPlaying = idx == state.currentQueueIndex,
                                isOffline = tr.id in state.offlineIds,
                                isDownloading = tr.id in state.downloadingIds,
                                onClick = { viewModel.jumpToQueueIndex(idx) },
                                onEnqueue = null,
                                onToggleOffline = { viewModel.toggleOfflineTrack(tr) },
                            )
                        }
                    }
                }
            }
        }
    }

    // Confirm Move to Audiobooks Dialog
    if (confirmPromoteAlbum != null) {
        val target = confirmPromoteAlbum!!
        AlertDialog(
            onDismissRequest = { confirmPromoteAlbum = null },
            title = { Text("Move to Audiobooks?") },
            text = {
                Text("Move \"${target.title}\" out of MP3s/Music and unpack it into U:\\Media\\Audiobooks so MyLibrary Audio indexes it with audiobook bookmarks?")
            },
            confirmButton = {
                Button(
                    onClick = {
                        viewModel.promoteAlbumToAudiobooks(target)
                        confirmPromoteAlbum = null
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = AccentViolet),
                ) {
                    Text("Move to Audiobooks")
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmPromoteAlbum = null }) { Text("Cancel") }
            },
        )
    }
}

@Composable
private fun CoverArtworkBox(coverUrl: String, modifier: Modifier = Modifier) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(10.dp))
            .background(Brush.linearGradient(listOf(Color(0xFF311042), Color(0xFF831843)))),
        contentAlignment = Alignment.Center,
    ) {
        Icon(Icons.Rounded.MusicNote, contentDescription = null, tint = AccentPink, modifier = Modifier.size(28.dp))
        if (coverUrl.isNotBlank()) {
            AsyncImage(
                model = coverUrl,
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}

@Composable
private fun MiniPlayerBar(
    track: MusicTrack,
    isPlaying: Boolean,
    positionMs: Long,
    durationMs: Long,
    onOpenFull: () -> Unit,
    onPlayPause: () -> Unit,
    onNext: () -> Unit,
) {
    Surface(
        color = Color(0xFF170B28),
        tonalElevation = 6.dp,
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onOpenFull() },
    ) {
        Column {
            val pct = if (durationMs > 0L) (positionMs.toFloat() / durationMs.toFloat()).coerceIn(0f, 1f) else 0f
            LinearProgressIndicator(
                progress = { pct },
                modifier = Modifier.fillMaxWidth().height(2.dp),
                color = AccentPink,
                trackColor = CardHover,
            )
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                CoverArtworkBox(coverUrl = track.coverUrl, modifier = Modifier.size(44.dp))
                Spacer(Modifier.width(10.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(track.title, color = TextPrimary, fontWeight = FontWeight.Bold, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text("${track.artist} • ${track.album}", color = TextMuted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                IconButton(onClick = onPlayPause) {
                    Icon(
                        if (isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                        contentDescription = "Play/Pause",
                        tint = TextPrimary,
                    )
                }
                IconButton(onClick = onNext) {
                    Icon(Icons.Rounded.SkipNext, contentDescription = "Next", tint = TextPrimary)
                }
            }
        }
    }
}

@Composable
private fun TrackRowItem(
    track: MusicTrack,
    isPlaying: Boolean,
    isOffline: Boolean,
    isDownloading: Boolean,
    onClick: () -> Unit,
    onEnqueue: (() -> Unit)?,
    onToggleOffline: () -> Unit,
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 3.dp)
            .clickable { onClick() },
        colors = CardDefaults.cardColors(
            containerColor = if (isPlaying) Color(0xFF3B0A2A) else CardSlate,
        ),
        shape = RoundedCornerShape(10.dp),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                modifier = Modifier
                    .size(36.dp)
                    .clip(RoundedCornerShape(8.dp))
                    .background(Color(0x33EC4899)),
                contentAlignment = Alignment.Center,
            ) {
                if (isPlaying) {
                    Icon(Icons.Rounded.GraphicEq, contentDescription = null, tint = AccentPink, modifier = Modifier.size(20.dp))
                } else {
                    Text(
                        text = if (track.trackNum > 0) track.trackNum.toString() else "♪",
                        color = TextPrimary,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
            Spacer(Modifier.width(10.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    track.title,
                    color = TextPrimary,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 14.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    "${track.artist} • ${track.album}${if (track.durationLabel.isNotBlank()) " • ${track.durationLabel}" else ""}",
                    color = TextMuted,
                    fontSize = 11.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (onEnqueue != null) {
                IconButton(onClick = onEnqueue, modifier = Modifier.size(32.dp)) {
                    Icon(Icons.Rounded.PlaylistAdd, contentDescription = "Add to Queue", tint = TextMuted, modifier = Modifier.size(19.dp))
                }
            }
            IconButton(onClick = onToggleOffline, modifier = Modifier.size(32.dp)) {
                when {
                    isDownloading -> CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = AccentPink)
                    isOffline -> Icon(Icons.Rounded.CloudDone, contentDescription = "Offline Ready", tint = Color(0xFF4ADE80), modifier = Modifier.size(18.dp))
                    else -> Icon(Icons.Rounded.CloudDownload, contentDescription = "Save Offline", tint = TextMuted, modifier = Modifier.size(18.dp))
                }
            }
        }
    }
}

@Composable
private fun SongsTabContent(
    state: MusicUiState,
    onPlayIndex: (Int) -> Unit,
    onEnqueue: (MusicTrack) -> Unit,
    onToggleOffline: (MusicTrack) -> Unit,
    onLoadMore: () -> Unit,
) {
    if (state.isLoading && state.tracks.isEmpty()) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator(color = AccentPink)
        }
        return
    }
    if (state.errorMessage != null && state.tracks.isEmpty()) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("Offline or server unreachable: ${state.errorMessage}", color = Color(0xFFFCA5A5), fontSize = 13.sp)
        }
        return
    }
    LazyColumn(modifier = Modifier.fillMaxSize()) {
        itemsIndexed(state.tracks, key = { _, t -> t.id }) { idx, tr ->
            if (idx >= state.tracks.lastIndex - 8) {
                LaunchedEffect(state.tracks.size) { onLoadMore() }
            }
            TrackRowItem(
                track = tr,
                isPlaying = state.currentTrack?.id == tr.id,
                isOffline = tr.id in state.offlineIds,
                isDownloading = tr.id in state.downloadingIds,
                onClick = { onPlayIndex(idx) },
                onEnqueue = { onEnqueue(tr) },
                onToggleOffline = { onToggleOffline(tr) },
            )
        }
    }
}

@Composable
private fun AlbumsTabContent(
    state: MusicUiState,
    onOpenAlbum: (MusicAlbum) -> Unit,
    onPlayAlbum: (MusicAlbum, Boolean) -> Unit,
    onPromoteAlbum: (MusicAlbum) -> Unit,
    onLoadMore: () -> Unit,
) {
    if (state.isLoading && state.albums.isEmpty()) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator(color = AccentPink)
        }
        return
    }
    LazyVerticalGrid(
        columns = GridCells.Adaptive(minSize = 156.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        contentPadding = PaddingValues(vertical = 6.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        items(state.albums, key = { it.id }) { alb ->
            if (alb.id == state.albums.lastOrNull()?.id) {
                LaunchedEffect(state.albums.size) { onLoadMore() }
            }
            Card(
                colors = CardDefaults.cardColors(containerColor = CardSlate),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.clickable { onOpenAlbum(alb) },
            ) {
                Column(Modifier.padding(9.dp)) {
                    CoverArtworkBox(
                        coverUrl = alb.coverUrl,
                        modifier = Modifier
                            .fillMaxWidth()
                            .aspectRatio(1f),
                    )
                    Spacer(Modifier.height(6.dp))
                    Text(alb.title, color = TextPrimary, fontWeight = FontWeight.Bold, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text("${alb.artist} • ${alb.tracksCount} tracks", color = TextMuted, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        AssistChip(
                            onClick = { onPlayAlbum(alb, false) },
                            label = { Text("Play", fontSize = 11.sp) },
                            leadingIcon = { Icon(Icons.Rounded.PlayArrow, contentDescription = null, modifier = Modifier.size(15.dp)) },
                        )
                        IconButton(onClick = { onPlayAlbum(alb, true) }, modifier = Modifier.size(32.dp)) {
                            Icon(Icons.Rounded.Shuffle, contentDescription = "Shuffle", tint = TextMuted, modifier = Modifier.size(16.dp))
                        }
                        if (alb.containerKind == "zip" || alb.containerKind == "folder") {
                            IconButton(onClick = { onPromoteAlbum(alb) }, modifier = Modifier.size(32.dp)) {
                                Icon(Icons.Rounded.LibraryBooks, contentDescription = "Move to Audiobooks", tint = AccentViolet, modifier = Modifier.size(16.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ArtistsTabContent(
    state: MusicUiState,
    onSelectArtist: (String) -> Unit,
    onLoadMore: () -> Unit,
) {
    LazyColumn(modifier = Modifier.fillMaxSize()) {
        itemsIndexed(state.artists, key = { _, a -> a.name }) { idx, ar ->
            if (idx >= state.artists.lastIndex - 6) {
                LaunchedEffect(state.artists.size) { onLoadMore() }
            }
            Card(
                colors = CardDefaults.cardColors(containerColor = CardSlate),
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 3.dp)
                    .clickable { onSelectArtist(ar.name) },
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 11.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(ar.name, color = TextPrimary, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                        Text("${ar.tracksCount} songs • ${ar.albumsCount} album(s)", color = TextMuted, fontSize = 12.sp)
                    }
                    Icon(Icons.Rounded.PlayArrow, contentDescription = null, tint = AccentPink)
                }
            }
        }
    }
}

@Composable
private fun OfflineTabContent(
    state: MusicUiState,
    onPlayIndex: (Int) -> Unit,
    onRemoveOffline: (MusicTrack) -> Unit,
    onClearAll: () -> Unit,
) {
    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "${state.offlineTracks.size} offline song(s) cached on device",
                color = TextMuted,
                fontSize = 12.sp,
            )
            if (state.offlineTracks.isNotEmpty()) {
                TextButton(onClick = onClearAll) {
                    Icon(Icons.Rounded.DeleteOutline, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Clear All", fontSize = 12.sp)
                }
            }
        }
        if (state.offlineTracks.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    "Tap the cloud download icon on any song or album to cache it for offline listening.",
                    color = TextMuted,
                    fontSize = 13.sp,
                )
            }
        } else {
            LazyColumn(Modifier.fillMaxSize()) {
                itemsIndexed(state.offlineTracks, key = { _, t -> t.id }) { idx, tr ->
                    TrackRowItem(
                        track = tr,
                        isPlaying = state.currentTrack?.id == tr.id,
                        isOffline = true,
                        isDownloading = false,
                        onClick = { onPlayIndex(idx) },
                        onEnqueue = null,
                        onToggleOffline = { onRemoveOffline(tr) },
                    )
                }
            }
        }
    }
}

@Composable
private fun SettingsTabContent(
    state: MusicUiState,
    onSave: (com.mylibrary.music.data.MusicSettings) -> Unit,
    onRescan: () -> Unit,
    onCheckUpdate: () -> Unit,
    onInstallUpdate: () -> Unit,
) {
    var lanUrl by remember(state.settings) { mutableStateOf(state.settings.lanServerUrl) }
    var extUrl by remember(state.settings) { mutableStateOf(state.settings.externalServerUrl) }
    var srvUser by remember(state.settings) { mutableStateOf(state.settings.serverUsername) }
    var srvPass by remember(state.settings) { mutableStateOf(state.settings.serverPassword) }
    var davEnabled by remember(state.settings) { mutableStateOf(state.settings.webDavEnabled) }
    var davLan by remember(state.settings) { mutableStateOf(state.settings.webDavLanUrl) }
    var davExt by remember(state.settings) { mutableStateOf(state.settings.webDavExternalUrl) }
    var davUser by remember(state.settings) { mutableStateOf(state.settings.webDavUsername) }
    var davPass by remember(state.settings) { mutableStateOf(state.settings.webDavPassword) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // OTA Updater Card
        Card(colors = CardDefaults.cardColors(containerColor = CardSlate)) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "App Version & OTA Self-Updater",
                    color = TextPrimary,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 15.sp,
                )
                Text(
                    "Installed: v${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})",
                    color = TextMuted,
                    fontSize = 12.sp,
                )
                state.updateInfo?.let { info ->
                    Text(
                        if (info.isNewerThanInstalled) "New update available: v${info.versionName} (build ${info.versionCode})"
                        else "Latest published: v${info.versionName} (up to date)",
                        color = if (info.isNewerThanInstalled) AccentPink else Color(0xFF4ADE80),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    if (info.notes.isNotBlank()) {
                        Text(info.notes, color = TextMuted, fontSize = 11.sp)
                    }
                }
                if (state.isDownloadingUpdate) {
                    LinearProgressIndicator(
                        progress = { state.updateProgressPct / 100f },
                        modifier = Modifier.fillMaxWidth(),
                        color = AccentPink,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = onCheckUpdate, enabled = !state.isCheckingUpdate) {
                        Icon(Icons.Rounded.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("Check Updates")
                    }
                    if (state.updateInfo != null) {
                        Button(
                            onClick = onInstallUpdate,
                            enabled = !state.isDownloadingUpdate,
                            colors = ButtonDefaults.buttonColors(containerColor = AccentPink),
                        ) {
                            Icon(Icons.Rounded.SystemUpdate, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(4.dp))
                            Text(if (state.updateInfo.isNewerThanInstalled) "Install Update" else "Reinstall APK")
                        }
                    }
                }
            }
        }

        // Server Connection Card
        Card(colors = CardDefaults.cardColors(containerColor = CardSlate)) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("MyLibrary Server Connection", color = TextPrimary, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp)
                OutlinedTextField(value = lanUrl, onValueChange = { lanUrl = it }, label = { Text("LAN Server URL") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                OutlinedTextField(value = extUrl, onValueChange = { extUrl = it }, label = { Text("External Server URL (optional failover)") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(value = srvUser, onValueChange = { srvUser = it }, label = { Text("Server User (opt)") }, modifier = Modifier.weight(1f), singleLine = true)
                    OutlinedTextField(
                        value = srvPass,
                        onValueChange = { srvPass = it },
                        label = { Text("Server Password") },
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                    Text("Enable WebDAV OTA Fallback (Apps/Music)", color = TextPrimary, fontSize = 13.sp)
                    Switch(checked = davEnabled, onCheckedChange = { davEnabled = it })
                }
                if (davEnabled) {
                    OutlinedTextField(value = davLan, onValueChange = { davLan = it }, label = { Text("WebDAV LAN URL") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    OutlinedTextField(value = davExt, onValueChange = { davExt = it }, label = { Text("WebDAV External URL (opt)") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(value = davUser, onValueChange = { davUser = it }, label = { Text("WebDAV User") }, modifier = Modifier.weight(1f), singleLine = true)
                        OutlinedTextField(
                            value = davPass,
                            onValueChange = { davPass = it },
                            label = { Text("WebDAV Password") },
                            visualTransformation = PasswordVisualTransformation(),
                            modifier = Modifier.weight(1f),
                            singleLine = true,
                        )
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            onSave(
                                state.settings.copy(
                                    lanServerUrl = lanUrl,
                                    externalServerUrl = extUrl,
                                    serverUsername = srvUser,
                                    serverPassword = srvPass,
                                    webDavEnabled = davEnabled,
                                    webDavLanUrl = davLan,
                                    webDavExternalUrl = davExt,
                                    webDavUsername = davUser,
                                    webDavPassword = davPass,
                                )
                            )
                        },
                        colors = ButtonDefaults.buttonColors(containerColor = AccentPink),
                    ) {
                        Text("Save Settings")
                    }
                    OutlinedButton(onClick = onRescan) {
                        Icon(Icons.Rounded.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("Rescan NAS MP3s")
                    }
                }
            }
        }
        Spacer(Modifier.height(24.dp))
    }
}
