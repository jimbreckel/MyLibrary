package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.Audiobook
import com.mylibrary.audiobook.data.DownloadProgress
import com.mylibrary.audiobook.data.formatHms

@Composable
fun LibraryScreen(
    books: List<Audiobook>,
    totalCount: Int,
    isLoading: Boolean,
    isLoadingMore: Boolean,
    hasMore: Boolean,
    error: String?,
    searchQuery: String,
    sortMode: String,
    libraryFilter: String,
    onlyInteresting: Boolean,
    newAdditionsDays: Int,
    selectedTagShelf: String?,
    selectedAuthorShelf: String?,
    selectedPublisherShelf: String?,
    interestingCount: Int,
    new30dCount: Int,
    openingBookId: String?,
    activeDownloads: Map<String, DownloadProgress>,
    onSearchChange: (String) -> Unit,
    onSearchSubmit: () -> Unit,
    onSortChange: (String) -> Unit,
    onFilterChange: (String) -> Unit,
    onSelectInteresting: (Boolean) -> Unit,
    onSelectNewAdditions: (Int) -> Unit,
    onSelectTagShelf: (String?) -> Unit,
    onSelectAuthorShelf: (String?) -> Unit,
    onClearShelfFilters: () -> Unit,
    onLoadMore: () -> Unit,
    onRefresh: () -> Unit,
    onSyncWebDav: () -> Unit,
    onPlayBook: (Audiobook) -> Unit,
    onOpenBook: (Audiobook) -> Unit = onPlayBook,
    onDownloadBook: (Audiobook) -> Unit,
    onCancelDownload: (String) -> Unit,
    onToggleInteresting: (Audiobook) -> Unit,
    onAddTag: (Audiobook, String) -> Unit,
    onRemoveTag: (Audiobook, String) -> Unit,
    onToggleFinished: (Audiobook) -> Unit,
    onResetProgress: (Audiobook) -> Unit,
    onDeleteDownloadOnly: (Audiobook) -> Unit = {},
    onRemoveFromPhone: (Audiobook) -> Unit = {},
    onOpenBookSync: (Audiobook) -> Unit = {},
    showMoonSync: Boolean = true,
) {
    var detailBookId by remember { mutableStateOf<String?>(null) }
    var confirmRemoveBook by remember { mutableStateOf<Audiobook?>(null) }
    var showSearchHelp by remember { mutableStateOf(false) }

    val activeDetailBook = remember(books, detailBookId) {
        detailBookId?.let { id -> books.firstOrNull { it.id == id } }
    }

    val hasActiveCatalogShelf = onlyInteresting || newAdditionsDays > 0 ||
        !selectedTagShelf.isNullOrBlank() || !selectedAuthorShelf.isNullOrBlank() || !selectedPublisherShelf.isNullOrBlank()

    val inProgressBooks = remember(books) {
        books.filter {
            val bm = it.bookmarkState
            bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
        }
            .sortedByDescending { it.bookmarkState?.updatedEpoch ?: 0.0 }
            .take(10)
    }

    val filteredBooks = remember(books, libraryFilter) {
        when (libraryFilter) {
            "in_progress" -> books.filter {
                val bm = it.bookmarkState
                bm != null && bm.progressPct > 0.1 && !bm.effectivelyFinished
            }
            "unfinished" -> books.filter { it.bookmarkState?.effectivelyFinished != true }
            "finished" -> books.filter { it.bookmarkState?.effectivelyFinished == true }
            else -> books
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MyLibColors.BgDeep)
            .padding(horizontal = 14.dp),
    ) {
        // Top Title & Actions
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 12.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column {
                Text("MyLibrary Audio", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, color = MyLibColors.TextPrimary)
                Text(
                    text = if (totalCount > 0) "$totalCount NAS Audiobooks" else "Stream or download from NAS",
                    fontSize = 12.sp,
                    color = MyLibColors.TextMuted,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                FilledTonalButton(
                    onClick = onSyncWebDav,
                    shape = RoundedCornerShape(10.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                    colors = ButtonDefaults.filledTonalButtonColors(containerColor = MyLibColors.Emerald.copy(alpha = 0.16f)),
                ) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = "Sync Bookmarks", tint = MyLibColors.Emerald, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Sync", color = MyLibColors.Emerald, fontSize = 12.sp, fontWeight = FontWeight.ExtraBold)
                }
                IconButton(onClick = onRefresh) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Refresh", tint = MyLibColors.SkyAccent)
                }
            }
        }

        // Rich Catalog Search Bar (supports author:, title:, tag:, desc:, pub:, -exclude)
        OutlinedTextField(
            value = searchQuery,
            onValueChange = onSearchChange,
            placeholder = { Text("Search title, author, tag:, desc:, -exclude...") },
            leadingIcon = { Icon(Icons.Rounded.Search, contentDescription = null) },
            trailingIcon = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (searchQuery.isNotBlank()) {
                        IconButton(onClick = { onSearchChange(""); onSearchSubmit() }) {
                            Icon(Icons.Rounded.Close, contentDescription = "Clear")
                        }
                    }
                    IconButton(onClick = { showSearchHelp = !showSearchHelp }) {
                        Icon(
                            Icons.Rounded.Tune,
                            contentDescription = "Search operators",
                            tint = if (showSearchHelp) MyLibColors.SkyAccent else MyLibColors.TextMuted,
                        )
                    }
                }
            },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            keyboardActions = KeyboardActions(onSearch = { onSearchSubmit() }),
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier.fillMaxWidth(),
        )

        if (showSearchHelp || searchQuery.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            val ops = listOf("author:", "title:", "tag:", "desc:", "pub:", "year:", "-")
            LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                items(ops, key = { it }) { op ->
                    AssistChip(
                        onClick = {
                            val sep = if (searchQuery.isBlank() || searchQuery.endsWith(" ")) "" else " "
                            onSearchChange("$searchQuery$sep$op")
                        },
                        label = { Text(if (op == "-") "-exclude" else op, fontSize = 11.sp, color = MyLibColors.SkyLight) },
                    )
                }
            }
        }

        // Active Bookshelf Banner (when filtering by Interesting, New Additions, Tag, Author, or Publisher)
        if (hasActiveCatalogShelf) {
            Spacer(Modifier.height(6.dp))
            val shelfLabel = when {
                onlyInteresting -> "★ Interesting Audiobooks ($totalCount)"
                newAdditionsDays > 0 -> "✨ New Additions — Last ${newAdditionsDays}d ($totalCount)"
                !selectedTagShelf.isNullOrBlank() -> "🏷 Tag Shelf: $selectedTagShelf ($totalCount)"
                !selectedAuthorShelf.isNullOrBlank() -> "👤 Author: $selectedAuthorShelf ($totalCount)"
                !selectedPublisherShelf.isNullOrBlank() -> "🏢 Publisher: $selectedPublisherShelf ($totalCount)"
                else -> ""
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(MyLibColors.PurplePrimary.copy(alpha = 0.22f))
                    .border(1.dp, MyLibColors.PurpleLight.copy(alpha = 0.55f), RoundedCornerShape(10.dp))
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = shelfLabel,
                    color = MyLibColors.PurpleSoft,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    text = "Clear",
                    color = MyLibColors.SkyLight,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.ExtraBold,
                    modifier = Modifier
                        .clickable { onClearShelfFilters() }
                        .padding(start = 10.dp, top = 2.dp, bottom = 2.dp),
                )
            }
        }

        Spacer(Modifier.height(6.dp))

        // Sort Chips
        val sortOptions = listOf("recent" to "Recent", "added" to "New", "title" to "Title", "author" to "Author")
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            sortOptions.forEach { (key, label) ->
                FilterChip(
                    selected = sortMode == key,
                    onClick = { onSortChange(key) },
                    label = { Text(label, fontSize = 12.sp) },
                )
            }
        }

        // Quick Catalog Shelf & Status Filter Chips
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            item(key = "f_all") {
                FilterChip(
                    selected = !hasActiveCatalogShelf && libraryFilter == "all",
                    onClick = { onClearShelfFilters() },
                    label = { Text("All", fontSize = 11.sp) },
                )
            }
            item(key = "f_interesting") {
                FilterChip(
                    selected = onlyInteresting,
                    onClick = { onSelectInteresting(!onlyInteresting) },
                    label = { Text("★ Interesting ($interestingCount)", fontSize = 11.sp) },
                )
            }
            item(key = "f_new") {
                FilterChip(
                    selected = newAdditionsDays > 0,
                    onClick = { onSelectNewAdditions(if (newAdditionsDays > 0) 0 else 30) },
                    label = { Text("✨ New 30d ($new30dCount)", fontSize = 11.sp) },
                )
            }
            item(key = "f_prog") {
                FilterChip(
                    selected = libraryFilter == "in_progress",
                    onClick = { onFilterChange(if (libraryFilter == "in_progress") "all" else "in_progress") },
                    label = { Text("In Progress", fontSize = 11.sp) },
                )
            }
            item(key = "f_unfin") {
                FilterChip(
                    selected = libraryFilter == "unfinished",
                    onClick = { onFilterChange(if (libraryFilter == "unfinished") "all" else "unfinished") },
                    label = { Text("Unfinished", fontSize = 11.sp) },
                )
            }
            item(key = "f_fin") {
                FilterChip(
                    selected = libraryFilter == "finished",
                    onClick = { onFilterChange(if (libraryFilter == "finished") "all" else "finished") },
                    label = { Text("Finished", fontSize = 11.sp) },
                )
            }
        }

        if (error != null) {
            Spacer(Modifier.height(8.dp))
            Surface(
                color = MaterialTheme.colorScheme.error.copy(alpha = 0.16f),
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier.padding(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        text = "Server offline: $error\nSwitch to Downloads tab for offline listening.",
                        color = MyLibColors.Rose,
                        fontSize = 12.sp,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(onClick = onRefresh) { Text("Retry") }
                }
            }
        }

        if (isLoading && books.isEmpty()) {
            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MyLibColors.PurpleLight)
            }
            return
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 8.dp, bottom = 100.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // Continue Listening Carousel
            if (inProgressBooks.isNotEmpty() && searchQuery.isBlank() && !hasActiveCatalogShelf) {
                item(key = "continue_header") {
                    Text(
                        text = "Continue Listening",
                        color = MyLibColors.PurpleSoft,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(bottom = 4.dp),
                    )
                }
                item(key = "continue_row") {
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        items(inProgressBooks, key = { "cont_${it.id}" }) { book ->
                            val pct = book.bookmarkState?.progressPct ?: 0.0
                            Column(
                                modifier = Modifier
                                    .width(122.dp)
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(MyLibColors.BgCard)
                                    .border(1.dp, MyLibColors.PurpleLight.copy(alpha = 0.35f), RoundedCornerShape(12.dp))
                                    .clickable { onOpenBook(book) }
                                    .padding(8.dp),
                            ) {
                                Box(modifier = Modifier.fillMaxWidth().height(106.dp)) {
                                    AudiobookCover(
                                        coverUrl = book.coverUrl,
                                        title = book.title,
                                        modifier = Modifier.fillMaxSize(),
                                    )
                                    IconButton(
                                        onClick = { onPlayBook(book) },
                                        modifier = Modifier
                                            .align(Alignment.BottomEnd)
                                            .padding(4.dp)
                                            .size(28.dp)
                                            .clip(RoundedCornerShape(999.dp))
                                            .background(Color.Black.copy(alpha = 0.65f)),
                                    ) {
                                        Icon(
                                            imageVector = Icons.Rounded.PlayArrow,
                                            contentDescription = "Play ${book.title}",
                                            tint = MyLibColors.Emerald,
                                            modifier = Modifier.size(18.dp),
                                        )
                                    }
                                }
                                Spacer(Modifier.height(6.dp))
                                Text(book.title, color = MyLibColors.TextPrimary, fontSize = 12.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(
                                    text = "Ch.${(book.bookmarkState?.chapterIndex ?: 0) + 1} • ${String.format("%.0f%%", pct)}",
                                    color = MyLibColors.Emerald,
                                    fontSize = 11.sp,
                                    fontWeight = FontWeight.SemiBold,
                                )
                                Spacer(Modifier.height(4.dp))
                                LinearProgressIndicator(
                                    progress = { (pct / 100.0).toFloat().coerceIn(0f, 1f) },
                                    modifier = Modifier.fillMaxWidth().height(3.dp),
                                    color = MyLibColors.PurpleLight,
                                    trackColor = MyLibColors.BgSurface,
                                )
                            }
                        }
                    }
                }
            }

            items(filteredBooks, key = { it.id }) { book ->
                LibraryBookRow(
                    book = book,
                    isOpening = openingBookId == book.id,
                    showAddedDate = (sortMode == "added" || newAdditionsDays > 0),
                    downloadProgress = activeDownloads[book.id],
                    onOpen = { onOpenBook(book) },
                    onPlay = { onPlayBook(book) },
                    onOpenDetails = { detailBookId = book.id },
                    onDownload = { onDownloadBook(book) },
                    onCancelDownload = { onCancelDownload(book.id) },
                    onToggleInteresting = { onToggleInteresting(book) },
                    onTagClick = { tag -> onSelectTagShelf(tag) },
                    onToggleFinished = { onToggleFinished(book) },
                    onResetProgress = { onResetProgress(book) },
                    onDeleteDownloadOnly = { onDeleteDownloadOnly(book) },
                    onRemoveFromPhone = { confirmRemoveBook = book },
                    onOpenBookSync = { onOpenBookSync(book) },
                    showMoonSync = showMoonSync,
                )
            }

            if (hasMore || isLoadingMore) {
                item(key = "load_more_footer") {
                    LaunchedEffect(books.size) {
                        if (hasMore && !isLoadingMore) onLoadMore()
                    }
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 12.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        if (isLoadingMore) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                CircularProgressIndicator(color = MyLibColors.SkyAccent, strokeWidth = 2.dp, modifier = Modifier.size(20.dp))
                                Text("Loading more audiobooks (${books.size}/$totalCount)...", color = MyLibColors.TextMuted, fontSize = 12.sp)
                            }
                        } else {
                            OutlinedButton(onClick = onLoadMore, shape = RoundedCornerShape(10.dp)) {
                                Text("Load More (${books.size} of $totalCount)", color = MyLibColors.SkyLight, fontSize = 12.sp)
                            }
                        }
                    }
                }
            }
        }
    }

    if (activeDetailBook != null) {
        BookDetailSheet(
            book = activeDetailBook,
            onDismiss = { detailBookId = null },
            onPlay = { onPlayBook(activeDetailBook) },
            onDownload = { onDownloadBook(activeDetailBook) },
            onToggleInteresting = { onToggleInteresting(activeDetailBook) },
            onTagClick = { tag -> onSelectTagShelf(tag) },
            onAuthorClick = { author -> onSelectAuthorShelf(author) },
            onAddTag = { tag -> onAddTag(activeDetailBook, tag) },
            onRemoveTag = { tag -> onRemoveTag(activeDetailBook, tag) },
            onOpenBookmarkSync = if (showMoonSync) ({ onOpenBookSync(activeDetailBook) }) else null,
            onDeleteDownloadOnly = if (activeDetailBook.isDownloaded) ({ onDeleteDownloadOnly(activeDetailBook) }) else null,
            onRemoveFromPhone = { confirmRemoveBook = activeDetailBook },
        )
    }

    val pendingRemove = confirmRemoveBook
    if (pendingRemove != null) {
        ConfirmRemoveFromPhoneDialog(
            book = pendingRemove,
            onDismiss = { confirmRemoveBook = null },
            onConfirmRemoveEntirely = { onRemoveFromPhone(pendingRemove) },
            onDeleteDownloadOnly = if (pendingRemove.isDownloaded) ({ onDeleteDownloadOnly(pendingRemove) }) else null,
        )
    }
}

@Composable
private fun LibraryBookRow(
    book: Audiobook,
    isOpening: Boolean,
    showAddedDate: Boolean,
    downloadProgress: DownloadProgress?,
    onOpen: () -> Unit,
    onPlay: () -> Unit,
    onOpenDetails: () -> Unit,
    onDownload: () -> Unit,
    onCancelDownload: () -> Unit,
    onToggleInteresting: () -> Unit,
    onTagClick: (String) -> Unit,
    onToggleFinished: () -> Unit,
    onResetProgress: () -> Unit,
    onDeleteDownloadOnly: () -> Unit = {},
    onRemoveFromPhone: () -> Unit = {},
    onOpenBookSync: () -> Unit,
    showMoonSync: Boolean = true,
) {
    val bm = book.bookmarkState
    val pct = bm?.progressPct ?: 0.0
    val isFinished = bm?.effectivelyFinished == true
    var showRowMenu by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MyLibColors.BgSurface)
            .border(
                1.dp,
                when {
                    book.isInteresting -> Color(0xFFFBBF24).copy(alpha = 0.45f)
                    isFinished -> MyLibColors.Emerald.copy(alpha = 0.35f)
                    else -> MyLibColors.BorderSubtle
                },
                RoundedCornerShape(12.dp),
            )
            .clickable { onOpen() }
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            AudiobookCover(
                coverUrl = book.coverUrl,
                title = book.title,
                modifier = Modifier.size(62.dp),
            )
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = book.title,
                    color = MyLibColors.TextPrimary,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                if (book.authors.isNotBlank()) {
                    Text(
                        text = book.authors,
                        color = MyLibColors.TextSecondary,
                        fontSize = 12.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Spacer(Modifier.height(3.dp))
                if (downloadProgress != null && !downloadProgress.isFailed) {
                    LinearProgressIndicator(
                        progress = { downloadProgress.fraction },
                        modifier = Modifier.fillMaxWidth().height(4.dp),
                        color = MyLibColors.SkyAccent,
                    )
                    Text(
                        text = "Downloading Ch.${downloadProgress.currentChapter}/${downloadProgress.totalChapters} (${formatBytes(downloadProgress.bytesDownloaded)})",
                        color = MyLibColors.SkyLight,
                        fontSize = 11.sp,
                    )
                } else if (isFinished) {
                    Text(
                        text = "✓ Finished",
                        color = MyLibColors.Emerald,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                    )
                } else if (pct > 0.1) {
                    Text(
                        text = "Resume Ch.${(bm?.chapterIndex ?: 0) + 1} @ ${formatHms(bm?.positionSec ?: 0.0)} (${String.format("%.1f%%", pct)})",
                        color = MyLibColors.Emerald,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                } else if (showAddedDate && book.addedDate.isNotBlank()) {
                    Text("Added ${book.addedDate}", color = MyLibColors.SkyLight, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                } else if (book.isDownloaded) {
                    Text("Downloaded • Ready Offline", color = MyLibColors.Emerald, fontSize = 11.sp)
                } else {
                    Text("Tap to open • ▶ to play", color = MyLibColors.TextMuted, fontSize = 11.sp)
                }
            }
            // Explicit Play Button (starts playback immediately)
            IconButton(onClick = onPlay, modifier = Modifier.size(34.dp)) {
                Icon(
                    imageVector = Icons.Rounded.PlayCircle,
                    contentDescription = "Play ${book.title}",
                    tint = MyLibColors.PurpleLight,
                    modifier = Modifier.size(25.dp),
                )
            }
            // 1-Tap Interesting Star Button
            IconButton(onClick = onToggleInteresting, modifier = Modifier.size(34.dp)) {
                Icon(
                    imageVector = if (book.isInteresting) Icons.Rounded.Star else Icons.Rounded.StarBorder,
                    contentDescription = if (book.isInteresting) "Remove from Interesting" else "Mark Interesting",
                    tint = if (book.isInteresting) Color(0xFFFBBF24) else MyLibColors.TextMuted,
                    modifier = Modifier.size(21.dp),
                )
            }
            if (isOpening) {
                CircularProgressIndicator(color = MyLibColors.PurpleLight, strokeWidth = 2.5.dp, modifier = Modifier.size(22.dp))
            } else if (downloadProgress != null && !downloadProgress.isFailed) {
                IconButton(onClick = onCancelDownload, modifier = Modifier.size(34.dp)) {
                    Icon(Icons.Rounded.Cancel, contentDescription = "Cancel Download", tint = MyLibColors.Rose)
                }
            } else if (book.isDownloaded) {
                Icon(Icons.Rounded.OfflinePin, contentDescription = "Downloaded", tint = MyLibColors.Emerald, modifier = Modifier.size(20.dp))
            } else {
                IconButton(onClick = onDownload, modifier = Modifier.size(34.dp)) {
                    Icon(Icons.Rounded.DownloadForOffline, contentDescription = "Download", tint = MyLibColors.SkyAccent, modifier = Modifier.size(21.dp))
                }
            }
            Box {
                IconButton(onClick = { showRowMenu = true }, modifier = Modifier.size(30.dp)) {
                    Icon(Icons.Rounded.MoreVert, contentDescription = "Book Options", tint = MyLibColors.TextMuted, modifier = Modifier.size(19.dp))
                }
                DropdownMenu(expanded = showRowMenu, onDismissRequest = { showRowMenu = false }) {
                    if (showMoonSync) {
                        DropdownMenuItem(
                            text = { Text("Sync Audio ↔ Moon+ Ebook", color = MyLibColors.Emerald, fontWeight = FontWeight.Bold) },
                            leadingIcon = { Icon(Icons.Rounded.Sync, contentDescription = null, tint = MyLibColors.Emerald) },
                            onClick = { showRowMenu = false; onOpenBookSync() },
                        )
                    }
                    DropdownMenuItem(
                        text = { Text("Details, Synopsis & Tags") },
                        leadingIcon = { Icon(Icons.Rounded.Info, contentDescription = null) },
                        onClick = { showRowMenu = false; onOpenDetails() },
                    )
                    DropdownMenuItem(
                        text = { Text(if (book.isDownloaded) "Re-download All Chapters" else "Download for Offline") },
                        leadingIcon = { Icon(Icons.Rounded.DownloadForOffline, contentDescription = null) },
                        onClick = { showRowMenu = false; onDownload() },
                    )
                    DropdownMenuItem(
                        text = { Text(if (book.isInteresting) "Remove from Interesting" else "Mark as Interesting") },
                        leadingIcon = { Icon(if (book.isInteresting) Icons.Rounded.Star else Icons.Rounded.StarBorder, contentDescription = null) },
                        onClick = { showRowMenu = false; onToggleInteresting() },
                    )
                    DropdownMenuItem(
                        text = { Text(if (isFinished) "Mark as Unfinished" else "Mark as Finished") },
                        leadingIcon = { Icon(if (isFinished) Icons.Rounded.RemoveDone else Icons.Rounded.CheckCircle, contentDescription = null) },
                        onClick = { showRowMenu = false; onToggleFinished() },
                    )
                    if (pct > 0.1 || isFinished) {
                        DropdownMenuItem(
                            text = { Text("Reset Progress") },
                            leadingIcon = { Icon(Icons.Rounded.RestartAlt, contentDescription = null) },
                            onClick = { showRowMenu = false; onResetProgress() },
                        )
                    }
                    if (book.isDownloaded) {
                        DropdownMenuItem(
                            text = { Text("Delete Offline Download Only") },
                            leadingIcon = { Icon(Icons.Rounded.CloudOff, contentDescription = null) },
                            onClick = { showRowMenu = false; onDeleteDownloadOnly() },
                        )
                    }
                    HorizontalDivider(color = MyLibColors.BorderSubtle)
                    DropdownMenuItem(
                        text = { Text("Remove from This Phone", color = MyLibColors.Rose, fontWeight = FontWeight.Bold) },
                        leadingIcon = { Icon(Icons.Rounded.DeleteOutline, contentDescription = null, tint = MyLibColors.Rose) },
                        onClick = { showRowMenu = false; onRemoveFromPhone() },
                    )
                }
            }
        }

        // Clickable Tag Pills Row (tap any tag to open that Tag Bookshelf!)
        if (book.tags.isNotEmpty()) {
            LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                items(book.tags.take(3), key = { "${book.id}_$it" }) { tag ->
                    Surface(
                        color = MyLibColors.BgCard,
                        shape = RoundedCornerShape(999.dp),
                        border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.BorderSubtle),
                        modifier = Modifier.clickable { onTagClick(tag) },
                    ) {
                        Text(
                            text = tag,
                            color = MyLibColors.SkyLight,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                        )
                    }
                }
            }
        }
    }
}
