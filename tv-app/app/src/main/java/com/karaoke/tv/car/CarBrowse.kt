package com.karaoke.tv.car

import com.karaoke.tv.Discovery
import org.json.JSONArray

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
    const val CATEGORY = "category:"
    private const val TRACK = "track:"
    const val MAX_RECENTS = 50
    private val playlistId = Regex("[a-zA-Z0-9_]+")
    private const val UNKNOWN_ARTIST = "Unknown artist"

    data class ArtistGroup(val id: String, val name: String, val songs: List<Kept>)
    data class ResumePlan(val songs: List<Kept>, val startIndex: Int, val positionMs: Long)

    /** Parse stored comma-separated recent song IDs (most recent first). */
    fun parseRecents(raw: String?): List<String> =
        raw?.split(",")?.map { it.trim() }?.filter { it.isNotEmpty() }?.distinct().orEmpty()

    /** Record `songId` as just played, moving it to the front. */
    fun recordRecent(existing: List<String>, songId: String): List<String> =
        (listOf(songId) + existing.filter { it != songId }).take(MAX_RECENTS)

    fun serializeRecents(ids: List<String>): String = ids.joinToString(",")

    /** Playlist metadata comes only from this phone. Drop songs absent from the car catalogue. */
    fun categories(songs: List<Kept>, recent: List<String>, raw: String?, day: Int): List<Discovery.Row<Kept>> {
        val byId = songs.associateBy { it.id }
        val lists = runCatching { JSONArray(raw ?: "[]") }.getOrElse { JSONArray() }
        val playlists = (0 until lists.length()).mapNotNull { i ->
            val list = lists.optJSONObject(i) ?: return@mapNotNull null
            val ids = list.optJSONArray("songs") ?: return@mapNotNull null
            val id = list.optString("id")
            if (!playlistId.matches(id)) return@mapNotNull null
            Discovery.Row("playlist-$id", list.optString("name"),
                (0 until ids.length()).mapNotNull { byId[ids.optString(it)] })
        }
        return Discovery.rows(songs, day, recent, playlists, audioOnly = true)
    }

    // Media3 can return only the selected media ID. Carry the folder through the selection,
    // then put the original song IDs into the player for vocals, lyrics, history and caching.
    fun selection(key: String, songId: String) = "$TRACK$key/$songId"
    fun isSelection(id: String) = id.startsWith(TRACK)
    fun songId(id: String) = if (id.startsWith(TRACK)) id.substringAfterLast('/') else id
    fun queue(id: String, rows: List<Discovery.Row<Kept>>): List<Kept>? {
        if (!id.startsWith(TRACK) || '/' !in id) return null
        val key = id.removePrefix(TRACK).substringBeforeLast('/')
        return rows.firstOrNull { it.key == key && it.songs.any { song -> song.id == songId(id) } }?.songs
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
