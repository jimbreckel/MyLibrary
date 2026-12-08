package com.mylibrary.audiobook.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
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
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.AudiobookShelvesSummary

@Composable
fun ShelvesScreen(
    shelves: AudiobookShelvesSummary,
    isLoading: Boolean,
    inProgressCount: Int,
    onRefresh: () -> Unit,
    onOpenInteresting: () -> Unit,
    onOpenNewAdditions: (days: Int) -> Unit,
    onOpenInProgress: () -> Unit,
    onOpenTagShelf: (String) -> Unit,
    onOpenAuthorShelf: (String) -> Unit,
    onOpenPublisherShelf: (String) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MyLibColors.BgDeep)
            .padding(horizontal = 14.dp),
    ) {
        // Header
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 12.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column {
                Text("Bookshelves", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, color = MyLibColors.TextPrimary)
                Text(
                    text = "Interesting, New Additions & Tag Shelves (${shelves.totalAudiobooks} Audiobooks)",
                    fontSize = 12.sp,
                    color = MyLibColors.TextMuted,
                )
            }
            IconButton(onClick = onRefresh) {
                if (isLoading) {
                    CircularProgressIndicator(color = MyLibColors.SkyAccent, strokeWidth = 2.dp, modifier = Modifier.size(20.dp))
                } else {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Refresh Shelves", tint = MyLibColors.SkyAccent)
                }
            }
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 4.dp, bottom = 110.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            // Smart Catalog Shelves (2x2 Grid)
            item(key = "smart_shelves") {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        SmartShelfCard(
                            title = "Interesting",
                            subtitle = "Starred across web & app",
                            count = shelves.interestingCount,
                            icon = Icons.Rounded.Star,
                            accent = Color(0xFFFBBF24),
                            modifier = Modifier.weight(1f),
                            onClick = onOpenInteresting,
                        )
                        SmartShelfCard(
                            title = "New (7 Days)",
                            subtitle = "Latest NAS additions",
                            count = shelves.new7dCount,
                            icon = Icons.Rounded.AutoAwesome,
                            accent = MyLibColors.Emerald,
                            modifier = Modifier.weight(1f),
                            onClick = { onOpenNewAdditions(7) },
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        SmartShelfCard(
                            title = "New (30 Days)",
                            subtitle = "Recent monthly arrivals",
                            count = shelves.new30dCount,
                            icon = Icons.Rounded.CalendarMonth,
                            accent = MyLibColors.SkyAccent,
                            modifier = Modifier.weight(1f),
                            onClick = { onOpenNewAdditions(30) },
                        )
                        SmartShelfCard(
                            title = "In Progress",
                            subtitle = "Currently listening",
                            count = inProgressCount,
                            icon = Icons.Rounded.Headphones,
                            accent = MyLibColors.PurpleLight,
                            modifier = Modifier.weight(1f),
                            onClick = onOpenInProgress,
                        )
                    }
                }
            }

            // Tag Bookshelves Section
            item(key = "tags_header") {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Icon(Icons.Rounded.LocalOffer, contentDescription = null, tint = MyLibColors.SkyAccent, modifier = Modifier.size(18.dp))
                    Text(
                        text = "Tag Bookshelves (${shelves.tagShelves.size})",
                        color = MyLibColors.TextPrimary,
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }

            if (shelves.tagShelves.isEmpty()) {
                item(key = "tags_empty") {
                    Text(
                        text = if (isLoading) "Loading audiobook tag bookshelves..." else "No tag bookshelves loaded yet. Pull/tap refresh while connected to your NAS.",
                        color = MyLibColors.TextMuted,
                        fontSize = 13.sp,
                    )
                }
            } else {
                // 2-column rows for clean tactile shelf cards
                val rows = shelves.tagShelves.chunked(2)
                items(rows, key = { row -> row.joinToString("|") { it.name } }) { pair ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        pair.forEach { shelf ->
                            Row(
                                modifier = Modifier
                                    .weight(1f)
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(MyLibColors.BgSurface)
                                    .border(1.dp, MyLibColors.BorderSubtle, RoundedCornerShape(12.dp))
                                    .clickable { onOpenTagShelf(shelf.name) }
                                    .padding(horizontal = 12.dp, vertical = 12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    text = shelf.name,
                                    color = MyLibColors.TextPrimary,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                Spacer(Modifier.width(6.dp))
                                Surface(
                                    color = MyLibColors.PurplePrimary.copy(alpha = 0.25f),
                                    shape = RoundedCornerShape(999.dp),
                                ) {
                                    Text(
                                        text = "${shelf.count}",
                                        color = MyLibColors.PurpleSoft,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.ExtraBold,
                                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                                    )
                                }
                            }
                        }
                        if (pair.size == 1) {
                            Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }

            // Top Authors Shelf
            if (shelves.topAuthors.isNotEmpty()) {
                item(key = "authors_header") {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(Icons.Rounded.Person, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(18.dp))
                        Text(
                            text = "Top Authors",
                            color = MyLibColors.TextPrimary,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
                item(key = "authors_row") {
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(shelves.topAuthors, key = { "auth_${it.name}" }) { author ->
                            AssistChip(
                                onClick = { onOpenAuthorShelf(author.name) },
                                label = { Text("${author.name} (${author.count})", fontSize = 12.sp) },
                                leadingIcon = {
                                    Icon(Icons.Rounded.Person, contentDescription = null, tint = MyLibColors.PurpleLight, modifier = Modifier.size(15.dp))
                                },
                            )
                        }
                    }
                }
            }

            // Top Publishers Shelf
            if (shelves.topPublishers.isNotEmpty()) {
                item(key = "pubs_header") {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(Icons.Rounded.Business, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(18.dp))
                        Text(
                            text = "Publishers",
                            color = MyLibColors.TextPrimary,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
                item(key = "pubs_row") {
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(shelves.topPublishers, key = { "pub_${it.name}" }) { pub ->
                            AssistChip(
                                onClick = { onOpenPublisherShelf(pub.name) },
                                label = { Text("${pub.name} (${pub.count})", fontSize = 12.sp) },
                                leadingIcon = {
                                    Icon(Icons.Rounded.Apartment, contentDescription = null, tint = MyLibColors.Emerald, modifier = Modifier.size(15.dp))
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SmartShelfCard(
    title: String,
    subtitle: String,
    count: Int,
    icon: ImageVector,
    accent: Color,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(14.dp))
            .background(
                Brush.linearGradient(
                    listOf(accent.copy(alpha = 0.16f), MyLibColors.BgSurface)
                )
            )
            .border(1.dp, accent.copy(alpha = 0.45f), RoundedCornerShape(14.dp))
            .clickable { onClick() }
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(icon, contentDescription = null, tint = accent, modifier = Modifier.size(22.dp))
            Text(
                text = "$count",
                color = accent,
                fontSize = 18.sp,
                fontWeight = FontWeight.ExtraBold,
            )
        }
        Text(title, color = MyLibColors.TextPrimary, fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 1)
        Text(subtitle, color = MyLibColors.TextMuted, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}
