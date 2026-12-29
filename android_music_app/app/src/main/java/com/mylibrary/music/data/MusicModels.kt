package com.mylibrary.music.data

data class MusicTrack(
    val id: String,
    val albumId: String,
    val title: String,
    val artist: String,
    val album: String,
    val genre: String,
    val year: String,
    val trackNum: Int,
    val sizeBytes: Long,
    val durationSec: Int,
    val durationLabel: String,
    val format: String,
    val containerKind: String,
    val streamUrl: String,
    val coverUrl: String,
)

data class MusicAlbum(
    val id: String,
    val title: String,
    val artist: String,
    val genre: String,
    val year: String,
    val containerKind: String,
    val tracksCount: Int,
    val totalBytes: Long,
    val durationSec: Int,
    val durationLabel: String,
    val coverUrl: String,
)

data class MusicArtist(
    val name: String,
    val tracksCount: Int,
    val albumsCount: Int,
)

data class MusicGenre(
    val name: String,
    val count: Int,
)

data class MusicSummary(
    val totalTracks: Int = 0,
    val totalAlbums: Int = 0,
    val totalArtists: Int = 0,
    val genres: List<MusicGenre> = emptyList(),
)

data class MusicPageResult<T>(
    val items: List<T>,
    val total: Int,
    val page: Int,
    val hasMore: Boolean,
    val summary: MusicSummary? = null,
)
