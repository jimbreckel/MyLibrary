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
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mylibrary.audiobook.data.AudiobookShelvesSummary
import com.mylibrary.audiobook.data.ShelfCount

private val ALL_SHELF_GROUP_KEYS = setOf("listening", "new_additions", "tags", "authors", "publishers")

@Composable
fun ShelvesScreen(
    shelves: AudiobookShelvesSummary,
    isLoading: Boolean,
    inProgressCount: Int,
    finishedCount: Int,
    unfinishedCount: Int,
    downloadedCount: Int,
    activeLibraryFilter: String,
    onlyInteresting: Boolean,
    newAdditionsDays: Int,
    selectedTagShelf: String?,
    selectedAuthorShelf: String?,
    selectedPublisherShelf: String?,
    collapsedGroups: Set<String>,
    tagSortMode: String,
    onToggleGroupCollapsed: (groupKey: String, collapsed: Boolean) -> Unit,
    onSetAllGroupsCollapsed: (allKeys: Set<String>, collapsed: Boolean) -> Unit,
    onTagSortModeChange: (String) -> Unit,
    onRefresh: () -> Unit,
    onOpenAllAudiobooks: () -> Unit,
    onOpenInteresting: () -> Unit,
    onOpenNewAdditions: (days: Int) -> Unit,
    onOpenInProgress: () -> Unit,
    onOpenFinished: () -> Unit,
    onOpenUnfinished: () -> Unit,
    onOpenDownloadsTab: () -> Unit,
    onOpenTagShelf: (String) -> Unit,
    onOpenAuthorShelf: (String) -> Unit,
    onOpenPublisherShelf: (String) -> Unit,
) {
    var filterQuery by remember { mutableStateOf("") }
    val cleanQuery = filterQuery.trim().lowercase()

    // Auto-open whichever section holds the currently active shelf or matches an active search query
    val forceOpenListening = onlyInteresting || activeLibraryFilter in setOf("in_progress", "finished", "unfinished")
    val forceOpenNew = newAdditionsDays > 0
    val forceOpenTags = !selectedTagShelf.isNullOrBlank()
    val forceOpenAuthors = !selectedAuthorShelf.isNullOrBlank()
    val forceOpenPublishers = !selectedPublisherShelf.isNullOrBlank()

    fun isGroupOpen(key: String, forceOpen: Boolean): Boolean {
        if (cleanQuery.isNotEmpty() || forceOpen) return true
        return key !in collapsedGroups
    }

    val filteredTags = remember(shelves.tagShelves, cleanQuery, tagSortMode) {
        val base = if (cleanQuery.isEmpty()) shelves.tagShelves
        else shelves.tagShelves.filter { it.name.lowercase().contains(cleanQuery) }
        if (tagSortMode == "alpha") base.sortedBy { it.name.lowercase() }
        else base.sortedWith(compareByDescending<ShelfCount> { it.count }.thenBy { it.name.lowercase() })
    }

    val filteredAuthors = remember(shelves.topAuthors, cleanQuery) {
        if (cleanQuery.isEmpty()) shelves.topAuthors
        else shelves.topAuthors.filter { it.name.lowercase().contains(cleanQuery) }
    }

    val filteredPublishers = remember(shelves.topPublishers, cleanQuery) {
        if (cleanQuery.isEmpty()) shelves.topPublishers
        else shelves.topPublishers.filter { it.name.lowercase().contains(cleanQuery) }
    }

    val allExpanded = collapsedGroups.none { it in ALL_SHELF_GROUP_KEYS }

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
                .padding(top = 12.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text("Bookshelves", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold, color = MyLibColors.TextPrimary)
                Text(
                    text = "${shelves.totalAudiobooks} NAS Audiobooks • Organized Sections",
                    fontSize = 12.sp,
                    color = MyLibColors.TextMuted,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                TextButton(
                    onClick = { onSetAllGroupsCollapsed(ALL_SHELF_GROUP_KEYS, allExpanded) },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                ) {
                    Text(
                        text = if (allExpanded) "Collapse All" else "Expand All",
                        color = MyLibColors.SkyLight,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
                IconButton(onClick = onRefresh) {
                    if (isLoading) {
                        CircularProgressIndicator(color = MyLibColors.SkyAccent, strokeWidth = 2.dp, modifier = Modifier.size(20.dp))
                    } else {
                        Icon(Icons.Rounded.Refresh, contentDescription = "Sync & Refresh Shelves", tint = MyLibColors.SkyAccent)
                    }
                }
            }
        }

        // Quick Shelf / Tag / Author Filter Bar
        OutlinedTextField(
            value = filterQuery,
            onValueChange = { filterQuery = it },
            placeholder = { Text("Filter tag shelves, authors, publishers...", fontSize = 13.sp) },
            leadingIcon = { Icon(Icons.Rounded.FilterList, contentDescription = null, modifier = Modifier.size(19.dp)) },
            trailingIcon = {
                if (filterQuery.isNotBlank()) {
                    IconButton(onClick = { filterQuery = "" }) {
                        Icon(Icons.Rounded.Close, contentDescription = "Clear filter", modifier = Modifier.size(18.dp))
                    }
                }
            },
            singleLine = true,
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 10.dp),
        )

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 2.dp, bottom = 110.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // SECTION 1: Listening & Status
            if (cleanQuery.isEmpty() || listOf("interesting", "in progress", "downloaded", "offline", "finished", "unfinished", "all").any { it.contains(cleanQuery) }) {
                val open = isGroupOpen("listening", forceOpenListening)
                item(key = "hdr_listening") {
                    CollapsibleShelfGroupHeader(
                        title = "Listening & Status",
                        badgeText = "${shelves.totalAudiobooks} total",
                        icon = Icons.Rounded.Headphones,
                        accent = MyLibColors.PurpleLight,
                        isExpanded = open,
                        hasActiveSelection = forceOpenListening,
                        onToggle = { onToggleGroupCollapsed("listening", open) },
                    )
                }
                if (open) {
                    item(key = "body_listening") {
                        Column(verticalArrangement = Arrangement.spacedBy(9.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                SmartShelfCard(
                                    title = "In Progress",
                                    subtitle = "Currently listening",
                                    count = inProgressCount,
                                    icon = Icons.Rounded.Headphones,
                                    accent = MyLibColors.PurpleLight,
                                    isActive = activeLibraryFilter == "in_progress" && !onlyInteresting && newAdditionsDays == 0 && selectedTagShelf == null,
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenInProgress,
                                )
                                SmartShelfCard(
                                    title = "Interesting",
                                    subtitle = "Starred across web & app",
                                    count = shelves.interestingCount,
                                    icon = Icons.Rounded.Star,
                                    accent = Color(0xFFFBBF24),
                                    isActive = onlyInteresting,
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenInteresting,
                                )
                            }
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                SmartShelfCard(
                                    title = "Downloaded",
                                    subtitle = "Ready offline on phone",
                                    count = downloadedCount,
                                    icon = Icons.Rounded.OfflinePin,
                                    accent = MyLibColors.Emerald,
                                    isActive = false,
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenDownloadsTab,
                                )
                                SmartShelfCard(
                                    title = "Unfinished",
                                    subtitle = "Not yet completed",
                                    count = unfinishedCount,
                                    icon = Icons.Rounded.BookmarkBorder,
                                    accent = MyLibColors.SkyAccent,
                                    isActive = activeLibraryFilter == "unfinished",
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenUnfinished,
                                )
                            }
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                SmartShelfCard(
                                    title = "Finished",
                                    subtitle = "Completed audiobooks",
                                    count = finishedCount,
                                    icon = Icons.Rounded.CheckCircle,
                                    accent = MyLibColors.Emerald,
                                    isActive = activeLibraryFilter == "finished",
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenFinished,
                                )
                                SmartShelfCard(
                                    title = "All Audiobooks",
                                    subtitle = "Full NAS catalog",
                                    count = shelves.totalAudiobooks,
                                    icon = Icons.Rounded.LibraryMusic,
                                    accent = MyLibColors.SkyLight,
                                    isActive = !forceOpenListening && !forceOpenNew && !forceOpenTags && !forceOpenAuthors && !forceOpenPublishers && activeLibraryFilter == "all",
                                    modifier = Modifier.weight(1f),
                                    onClick = onOpenAllAudiobooks,
                                )
                            }
                        }
                    }
                }
            }

            // SECTION 2: New Additions
            if (cleanQuery.isEmpty() || "new additions recent 7 30 days".contains(cleanQuery)) {
                val open = isGroupOpen("new_additions", forceOpenNew)
                item(key = "hdr_new_additions") {
                    CollapsibleShelfGroupHeader(
                        title = "New Additions",
                        badgeText = "${shelves.new30dCount} in 30d",
                        icon = Icons.Rounded.AutoAwesome,
                        accent = MyLibColors.Emerald,
                        isExpanded = open,
                        hasActiveSelection = forceOpenNew,
                        onToggle = { onToggleGroupCollapsed("new_additions", open) },
                    )
                }
                if (open) {
                    item(key = "body_new_additions") {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            SmartShelfCard(
                                title = "New (7 Days)",
                                subtitle = "Latest NAS additions",
                                count = shelves.new7dCount,
                                icon = Icons.Rounded.AutoAwesome,
                                accent = MyLibColors.Emerald,
                                isActive = newAdditionsDays == 7,
                                modifier = Modifier.weight(1f),
                                onClick = { onOpenNewAdditions(7) },
                            )
                            SmartShelfCard(
                                title = "New (30 Days)",
                                subtitle = "Recent monthly arrivals",
                                count = shelves.new30dCount,
                                icon = Icons.Rounded.CalendarMonth,
                                accent = MyLibColors.SkyAccent,
                                isActive = newAdditionsDays == 30,
                                modifier = Modifier.weight(1f),
                                onClick = { onOpenNewAdditions(30) },
                            )
                        }
                    }
                }
            }

            // SECTION 3: Tag & Genre Bookshelves
            if (cleanQuery.isEmpty() || filteredTags.isNotEmpty()) {
                val open = isGroupOpen("tags", forceOpenTags)
                item(key = "hdr_tags") {
                    CollapsibleShelfGroupHeader(
                        title = "Tag & Genre Shelves",
                        badgeText = "${filteredTags.size}",
                        icon = Icons.Rounded.LocalOffer,
                        accent = MyLibColors.SkyAccent,
                        isExpanded = open,
                        hasActiveSelection = forceOpenTags,
                        trailingAction = if (open && filteredTags.size > 1) {
                            {
                                Surface(
                                    color = MyLibColors.BgDeep.copy(alpha = 0.7f),
                                    shape = RoundedCornerShape(999.dp),
                                    border = androidx.compose.foundation.BorderStroke(1.dp, MyLibColors.BorderSubtle),
                                    modifier = Modifier.clickable {
                                        onTagSortModeChange(if (tagSortMode == "alpha") "count" else "alpha")
                                    },
                                ) {
                                    Text(
                                        text = if (tagSortMode == "alpha") "Sort: A–Z" else "Sort: Count",
                                        color = MyLibColors.SkyLight,
                                        fontSize = 10.sp,
                                        fontWeight = FontWeight.Bold,
                                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                                    )
                                }
                            }
                        } else null,
                        onToggle = { onToggleGroupCollapsed("tags", open) },
                    )
                }

                if (open) {
                    if (filteredTags.isEmpty()) {
                        item(key = "tags_empty") {
                            Text(
                                text = if (isLoading) "Loading audiobook tag bookshelves..." else "No tag bookshelves loaded yet. Tap refresh while connected to your NAS.",
                                color = MyLibColors.TextMuted,
                                fontSize = 13.sp,
                                modifier = Modifier.padding(horizontal = 4.dp),
                            )
                        }
                    } else {
                        val rows = filteredTags.chunked(2)
                        items(rows, key = { row -> "tag_row_" + row.joinToString("|") { it.name } }) { pair ->
                            TwoColumnShelfRow(
                                pair = pair,
                                selectedName = selectedTagShelf,
                                pillBg = MyLibColors.PurplePrimary.copy(alpha = 0.25f),
                                pillFg = MyLibColors.PurpleSoft,
                                activeAccent = MyLibColors.SkyAccent,
                                onSelect = onOpenTagShelf,
                            )
                        }
                    }
                }
            }

            // SECTION 4: Top Authors
            if (shelves.topAuthors.isNotEmpty() && (cleanQuery.isEmpty() || filteredAuthors.isNotEmpty())) {
                val open = isGroupOpen("authors", forceOpenAuthors)
                item(key = "hdr_authors") {
                    CollapsibleShelfGroupHeader(
                        title = "Top Authors",
                        badgeText = "${filteredAuthors.size}",
                        icon = Icons.Rounded.Person,
                        accent = MyLibColors.PurpleLight,
                        isExpanded = open,
                        hasActiveSelection = forceOpenAuthors,
                        onToggle = { onToggleGroupCollapsed("authors", open) },
                    )
                }
                if (open) {
                    val rows = filteredAuthors.chunked(2)
                    items(rows, key = { row -> "auth_row_" + row.joinToString("|") { it.name } }) { pair ->
                        TwoColumnShelfRow(
                            pair = pair,
                            selectedName = selectedAuthorShelf,
                            pillBg = MyLibColors.PurpleLight.copy(alpha = 0.2f),
                            pillFg = MyLibColors.PurpleSoft,
                            activeAccent = MyLibColors.PurpleLight,
                            onSelect = onOpenAuthorShelf,
                        )
                    }
                }
            }

            // SECTION 5: Publishers
            if (shelves.topPublishers.isNotEmpty() && (cleanQuery.isEmpty() || filteredPublishers.isNotEmpty())) {
                val open = isGroupOpen("publishers", forceOpenPublishers)
                item(key = "hdr_publishers") {
                    CollapsibleShelfGroupHeader(
                        title = "Publishers",
                        badgeText = "${filteredPublishers.size}",
                        icon = Icons.Rounded.Apartment,
                        accent = MyLibColors.Emerald,
                        isExpanded = open,
                        hasActiveSelection = forceOpenPublishers,
                        onToggle = { onToggleGroupCollapsed("publishers", open) },
                    )
                }
                if (open) {
                    val rows = filteredPublishers.chunked(2)
                    items(rows, key = { row -> "pub_row_" + row.joinToString("|") { it.name } }) { pair ->
                        TwoColumnShelfRow(
                            pair = pair,
                            selectedName = selectedPublisherShelf,
                            pillBg = MyLibColors.Emerald.copy(alpha = 0.2f),
                            pillFg = MyLibColors.Emerald,
                            activeAccent = MyLibColors.Emerald,
                            onSelect = onOpenPublisherShelf,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun CollapsibleShelfGroupHeader(
    title: String,
    badgeText: String,
    icon: ImageVector,
    accent: Color,
    isExpanded: Boolean,
    hasActiveSelection: Boolean,
    trailingAction: (@Composable () -> Unit)? = null,
    onToggle: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(
                if (hasActiveSelection) accent.copy(alpha = 0.16f)
                else MyLibColors.BgSurface
            )
            .border(
                1.dp,
                if (hasActiveSelection) accent.copy(alpha = 0.55f) else MyLibColors.BorderSubtle,
                RoundedCornerShape(12.dp),
            )
            .clickable { onToggle() }
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.weight(1f),
        ) {
            Icon(icon, contentDescription = null, tint = accent, modifier = Modifier.size(18.dp))
            Text(
                text = title,
                color = MyLibColors.TextPrimary,
                fontSize = 14.sp,
                fontWeight = FontWeight.ExtraBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Surface(
                color = accent.copy(alpha = 0.18f),
                shape = RoundedCornerShape(999.dp),
            ) {
                Text(
                    text = badgeText,
                    color = accent,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                )
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (trailingAction != null) {
                trailingAction()
            }
            Icon(
                imageVector = if (isExpanded) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                contentDescription = if (isExpanded) "Collapse section" else "Expand section",
                tint = MyLibColors.TextMuted,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}

@Composable
private fun TwoColumnShelfRow(
    pair: List<ShelfCount>,
    selectedName: String?,
    pillBg: Color,
    pillFg: Color,
    activeAccent: Color,
    onSelect: (String) -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        pair.forEach { shelf ->
            val isSelected = selectedName != null && selectedName.equals(shelf.name, ignoreCase = true)
            Row(
                modifier = Modifier
                    .weight(1f)
                    .clip(RoundedCornerShape(12.dp))
                    .background(if (isSelected) activeAccent.copy(alpha = 0.18f) else MyLibColors.BgSurface)
                    .border(
                        1.dp,
                        if (isSelected) activeAccent.copy(alpha = 0.65f) else MyLibColors.BorderSubtle,
                        RoundedCornerShape(12.dp),
                    )
                    .clickable { onSelect(shelf.name) }
                    .padding(horizontal = 12.dp, vertical = 11.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = shelf.name,
                    color = MyLibColors.TextPrimary,
                    fontSize = 13.sp,
                    fontWeight = if (isSelected) FontWeight.Bold else FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(6.dp))
                Surface(
                    color = pillBg,
                    shape = RoundedCornerShape(999.dp),
                ) {
                    Text(
                        text = "${shelf.count}",
                        color = pillFg,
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

@Composable
private fun SmartShelfCard(
    title: String,
    subtitle: String,
    count: Int,
    icon: ImageVector,
    accent: Color,
    isActive: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(14.dp))
            .background(
                Brush.linearGradient(
                    listOf(
                        accent.copy(alpha = if (isActive) 0.28f else 0.16f),
                        MyLibColors.BgSurface,
                    )
                )
            )
            .border(
                if (isActive) 1.5.dp else 1.dp,
                accent.copy(alpha = if (isActive) 0.85f else 0.45f),
                RoundedCornerShape(14.dp),
            )
            .clickable { onClick() }
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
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
