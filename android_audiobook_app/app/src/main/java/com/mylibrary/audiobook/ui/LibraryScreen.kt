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
    error: String?,
    searchQuery: String,
    sortMode: String,
    openingBookId: String?,
    activeDownloads: Map<String, DownloadProgress>,
    onSearchChange: (String) -> Unit,
    onSearchSubmit: () -> Unit,
    onSortChange: (String) -> Unit,
    onRefresh: () -> Unit,
    onSyncWebDav: () -> Unit,
    onPlayBook: (Audiobook) -> Unit,
    onDownloadBook: (Audiobook) -> Unit,
    onCancelDownload: (String) -> Unit,
) {
    val inProgressBooks = remember(books) {
        books.filter { (it.bookmarkState?.progressPct ?: 0.0) > 0.1 }
            .sortedByDescending { it.bookmarkState?.updatedEpoch ?: 0.0 }
            .take(10)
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
            Row {
                IconButton(onClick = onSyncWebDav) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = "Sync WebDAV", tint = MyLibColors.Emerald)
                }
                IconButton(onClick = onRefresh) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Refresh", tint = MyLibColors.SkyAccent)
                }
            }
        }

        // Search Bar
        OutlinedTextField(
            value = searchQuery,
            onValueChange = onSearchChange,
            placeholder = { Text("Search audiobooks, authors, ASIN...") },
            leadingIcon = { Icon(Icons.Rounded.Search, contentDescription = null) },
            trailingIcon = {
                if (searchQuery.isNotBlank()) {
                    IconButton(onClick = { onSearchChange(""); onSearchSubmit() }) {
                        Icon(Icons.Rounded.Close, contentDescription = "Clear")
                    }
                }
            },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            keyboardActions = KeyboardActions(onSearch = { onSearchSubmit() }),
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier.fillMaxWidth(),
        )

        Spacer(Modifier.height(8.dp))

        // Sort Chips
        val sortOptions = listOf("recent" to "Recent", "title" to "Title", "author" to "Author", "added" to "Newly Added")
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
            if (inProgressBooks.isNotEmpty() && searchQuery.isBlank()) {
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
                                    .clickable { onPlayBook(book) }
                                    .padding(8.dp),
                            ) {
                                AudiobookCover(
                                    coverUrl = book.coverUrl,
                                    title = book.title,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .height(106.dp),
                                )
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

            items(books, key = { it.id }) { book ->
                LibraryBookRow(
                    book = book,
                    isOpening = openingBookId == book.id,
                    downloadProgress = activeDownloads[book.id],
                    onPlay = { onPlayBook(book) },
                    onDownload = { onDownloadBook(book) },
                    onCancelDownload = { onCancelDownload(book.id) },
                )
            }
        }
    }
}

@Composable
private fun LibraryBookRow(
    book: Audiobook,
    isOpening: Boolean,
    downloadProgress: DownloadProgress?,
    onPlay: () -> Unit,
    onDownload: () -> Unit,
    onCancelDownload: () -> Unit,
) {
    val bm = book.bookmarkState
    val pct = bm?.progressPct ?: 0.0

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MyLibColors.BgSurface)
            .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(12.dp))
            .clickable { onPlay() }
            .padding(10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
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
            Spacer(Modifier.height(4.dp))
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
            } else if (pct > 0.1) {
                Text(
                    text = "Resume Ch.${(bm?.chapterIndex ?: 0) + 1} @ ${formatHms(bm?.positionSec ?: 0.0)} (${String.format("%.1f%%", pct)})",
                    color = MyLibColors.Emerald,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            } else if (book.isDownloaded) {
                Text("Downloaded • Ready Offline", color = MyLibColors.Emerald, fontSize = 11.sp)
            } else {
                Text("Tap to stream from NAS", color = MyLibColors.TextMuted, fontSize = 11.sp)
            }
        }
        if (isOpening) {
            CircularProgressIndicator(color = MyLibColors.PurpleLight, strokeWidth = 2.5.dp, modifier = Modifier.size(24.dp))
        } else if (downloadProgress != null && !downloadProgress.isFailed) {
            IconButton(onClick = onCancelDownload) {
                Icon(Icons.Rounded.Cancel, contentDescription = "Cancel Download", tint = MyLibColors.Rose)
            }
        } else if (book.isDownloaded) {
            Icon(Icons.Rounded.OfflinePin, contentDescription = "Downloaded", tint = MyLibColors.Emerald, modifier = Modifier.size(24.dp))
        } else {
            IconButton(onClick = onDownload) {
                Icon(Icons.Rounded.DownloadForOffline, contentDescription = "Download", tint = MyLibColors.SkyAccent)
            }
        }
    }
}
