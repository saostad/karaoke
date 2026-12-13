package com.karaoke.tv.car

/**
 * Pure browse & playback-resumption logic for Android Auto (no Android dependencies, so unit tests
 * verify tabs, ordering, artist grouping, recent history, and startup resumption directly).
 */
object CarBrowse {
    const val ROOT = "root"
    const val RECENT_ROOT = "recent_root"
    const val TAB_HOME = "tab:home"
    const val TAB_RECENTS = "tab:recents"
    const val TAB_ARTISTS = "tab:artists"
    const val TAB_LIBRARY = "tab:library"
    const val DOWNLOADED = "folder:offline"
    const val ARTIST_PREFIX = "artist:"
    const val MAX_RECENTS = 50
    const val HOME_RECENT_LIMIT = 8
    private const val UNKNOWN_ARTIST = "Unknown artist"

    data class HomeEntry(val song: Kept, val group: String?)
    data class ArtistGroup(val id: String, val name: String, val songs: List<Kept>)
    data class ResumePlan(val songs: List<Kept>, val startIndex: Int, val positionMs: Long)

    /** Parse stored comma-separated recent song IDs (most recent first). */
    fun parseRecents(raw: String?): List<String> =
        raw?.split(",")?.map { it.trim() }?.filter { it.isNotEmpty() }?.distinct().orEmpty()

    /** Record `songId` as just played, moving it to the front. */
    fun recordRecent(existing: List<String>, songId: String): List<String> =
        (listOf(songId) + existing.filter { it != songId }).take(MAX_RECENTS)

    fun serializeRecents(ids: List<String>): String = ids.joinToString(",")

    /** Home tab: recently played songs first ("Recently played"), then newest-first ("Latest songs"). */
    fun homeEntries(songs: List<Kept>, recentIds: List<String>): List<HomeEntry> {
        val byId = songs.associateBy { it.id }
        val recent = recentIds.mapNotNull { byId[it] }.take(HOME_RECENT_LIMIT)
        if (recent.isEmpty()) return songs.map { HomeEntry(it, null) }
        val seen = recent.map { it.id }.toSet()
        val rest = songs.filter { it.id !in seen }
        return recent.map { HomeEntry(it, "Recently played") } +
            rest.map { HomeEntry(it, "Latest songs") }
    }

    /** Recents tab: played songs most-recent-first, falling back to newest-added if none played. */
    fun recents(songs: List<Kept>, recentIds: List<String>): List<Kept> {
        val byId = songs.associateBy { it.id }
        val played = recentIds.mapNotNull { byId[it] }
        return played.ifEmpty { songs }
    }

    /** Artists tab: grouped by artist (case-insensitive), sorted by song count desc then newest song. */
    fun artists(songs: List<Kept>): List<ArtistGroup> {
        val grouped = linkedMapOf<String, MutableList<Kept>>()
        val names = mutableMapOf<String, String>()
        for (s in songs) {
            val display = s.artist.trim().ifEmpty { UNKNOWN_ARTIST }
            val key = display.lowercase()
            grouped.getOrPut(key) { mutableListOf() }.add(s)
            names.putIfAbsent(key, display)
        }
        return grouped.entries
            .sortedByDescending { it.value.size }
            .map { (key, list) -> ArtistGroup("$ARTIST_PREFIX$key", names.getValue(key), list) }
    }

    fun artistSongs(songs: List<Kept>, artistId: String): List<Kept> =
        artists(songs).firstOrNull { it.id == artistId }?.songs.orEmpty()

    /** Library tab: all songs A–Z for when you want to find a song by name. */
    fun libraryAlphabetical(songs: List<Kept>): List<Kept> =
        songs.sortedBy { it.title.lowercase() }

    /**
     * Startup / playback resumption: picks the last played song (with saved position, reset to 0
     * if within 5s of the end), or the first song in newest-first order if nothing was played yet.
     */
    fun resumePlan(songs: List<Kept>, lastSongId: String?, lastPositionMs: Long): ResumePlan? {
        if (songs.isEmpty()) return null
        val matchedIndex = lastSongId?.let { id -> songs.indexOfFirst { it.id == id } }?.takeIf { it >= 0 }
        val idx = matchedIndex ?: 0
        val song = songs[idx]
        val durationMs = (song.duration * 1000).toLong()
        val pos = if (matchedIndex == null || lastPositionMs <= 0L ||
            (durationMs > 5000L && lastPositionMs >= durationMs - 5000L)) 0L else lastPositionMs
        return ResumePlan(songs, idx, pos)
    }
}
