package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.Audiobook
import com.mylibrary.audiobook.data.AudiobookSource
import com.mylibrary.audiobook.data.formatHms

@Composable
fun DownloadsScreen(
    appDownloadedBooks: List<Audiobook>,
    localFolderBooks: List<Audiobook>,
    localFolderUris: List<String>,
    isLoading: Boolean,
    storageBytes: Long,
    onPickLocalFolder: () -> Unit,
    onRemoveLocalFolder: (String) -> Unit,
    onRescan: () -> Unit,
    onSyncWebDav: () -> Unit,
    onPlayBook: (Audiobook) -> Unit,
    onDeleteAppDownload: (Audiobook) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MyLibColors.BgDeep)
            .padding(horizontal = 14.dp),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 12.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column {
                Text("Downloads & Offline", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, color = MyLibColors.TextPrimary)
                Text(
                    text = "${appDownloadedBooks.size} app downloads (${formatBytes(storageBytes)}) • ${localFolderBooks.size} local",
                    fontSize = 12.sp,
                    color = MyLibColors.TextMuted,
                )
            }
            Row {
                IconButton(onClick = onSyncWebDav) {
                    Icon(Icons.Rounded.CloudSync, contentDescription = "Sync WebDAV", tint = MyLibColors.Emerald)
                }
                IconButton(onClick = onRescan) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Rescan", tint = MyLibColors.SkyAccent)
                }
            }
        }

        // Action Bar to add phone Downloads / Audiobooks folders
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = onPickLocalFolder,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(10.dp),
            ) {
                Icon(Icons.Rounded.CreateNewFolder, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text("Add Local Downloads Folder", fontSize = 13.sp, fontWeight = FontWeight.Bold)
            }
        }

        if (localFolderUris.isNotEmpty()) {
            Spacer(Modifier.height(6.dp))
            localFolderUris.forEach { uri ->
                val pretty = uri.substringAfterLast("%3A").replace("%2F", "/").ifBlank { uri.takeLast(36) }
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text("📁 $pretty", color = MyLibColors.SkyLight, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                    TextButton(onClick = { onRemoveLocalFolder(uri) }, contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp)) {
                        Text("Remove", color = MyLibColors.Rose, fontSize = 11.sp)
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))

        if (isLoading && appDownloadedBooks.isEmpty() && localFolderBooks.isEmpty()) {
            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MyLibColors.PurpleLight)
            }
            return
        }

        if (appDownloadedBooks.isEmpty() && localFolderBooks.isEmpty()) {
            Box(
                modifier = Modifier.fillMaxSize().padding(24.dp),
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Icon(Icons.Rounded.DownloadDone, contentDescription = null, tint = MyLibColors.TextMuted, modifier = Modifier.size(48.dp))
                    Text(
                        text = "No offline audiobooks yet",
                        color = MyLibColors.TextPrimary,
                        fontWeight = FontWeight.Bold,
                        fontSize = 16.sp,
                    )
                    Text(
                        text = "Download any book from the Library tab, or tap \"Add Local Downloads Folder\" above to play .m4b / .mp3 audiobooks from your phone's Downloads with the exact same player controls, sleep timer, and WebDAV bookmarks.",
                        color = MyLibColors.TextMuted,
                        fontSize = 13.sp,
                    )
                }
            }
            return
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 4.dp, bottom = 100.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (appDownloadedBooks.isNotEmpty()) {
                item(key = "hdr_app_dl") {
                    Text(
                        text = "Downloaded from MyLibrary (${appDownloadedBooks.size})",
                        color = MyLibColors.Emerald,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
                items(appDownloadedBooks, key = { "dl_${it.id}" }) { book ->
                    DownloadBookCard(
                        book = book,
                        onPlay = { onPlayBook(book) },
                        onDelete = { onDeleteAppDownload(book) },
                    )
                }
            }

            if (localFolderBooks.isNotEmpty()) {
                item(key = "hdr_local_dl") {
                    Text(
                        text = "Local Phone Downloads (${localFolderBooks.size})",
                        color = MyLibColors.PurpleLight,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                items(localFolderBooks, key = { "loc_${it.id}" }) { book ->
                    DownloadBookCard(
                        book = book,
                        onPlay = { onPlayBook(book) },
                        onDelete = null,
                    )
                }
            }
        }
    }
}

@Composable
private fun DownloadBookCard(
    book: Audiobook,
    onPlay: () -> Unit,
    onDelete: (() -> Unit)?,
) {
    val bm = book.bookmarkState
    val pct = bm?.progressPct ?: 0.0
    val isLocal = book.source == AudiobookSource.LOCAL_DOWNLOADS

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MyLibColors.BgSurface)
            .border(
                1.dp,
                if (isLocal) MyLibColors.PurpleLight.copy(alpha = 0.3f) else MyLibColors.Emerald.copy(alpha = 0.3f),
                RoundedCornerShape(12.dp),
            )
            .clickable { onPlay() }
            .padding(10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        AudiobookCover(
            coverUrl = book.coverUrl,
            title = book.title,
            modifier = Modifier.size(60.dp),
        )
        Column(modifier = Modifier.weight(1f)) {
            Text(book.title, color = MyLibColors.TextPrimary, fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (book.authors.isNotBlank()) {
                Text(book.authors, color = MyLibColors.TextSecondary, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Text(
                text = "${book.chapters.size} ch • ${formatHms(book.totalDurationSec)} • ${formatBytes(book.totalSizeBytes)}",
                color = MyLibColors.TextMuted,
                fontSize = 11.sp,
            )
            if (pct > 0.1) {
                Text(
                    text = "Resume Ch.${(bm?.chapterIndex ?: 0) + 1} @ ${formatHms(bm?.positionSec ?: 0.0)} (${String.format("%.1f%%", pct)})",
                    color = MyLibColors.Emerald,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
        IconButton(onClick = onPlay) {
            Icon(Icons.Rounded.PlayCircle, contentDescription = "Play", tint = MyLibColors.PurpleLight, modifier = Modifier.size(32.dp))
        }
        if (onDelete != null) {
            IconButton(onClick = onDelete) {
                Icon(Icons.Rounded.DeleteOutline, contentDescription = "Delete Download", tint = MyLibColors.Rose)
            }
        }
    }
}
