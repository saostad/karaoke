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
    const val ACTION_DJ = "action:dj"
    const val ACTION_RADIO = "action:radio"
    const val ACTION_SURPRISE = "action:surprise"
    const val ACTION_SHUFFLE_ALL = "action:shuffle:all"
    const val ACTION_SHUFFLE_OFFLINE = "action:shuffle:offline"
    const val ACTION_SHUFFLE_ARTIST = "action:shuffle:artist:"
    const val ACTION_DJ_ARTIST = "action:dj:artist:"
    const val ACTION_SHUFFLE_CATEGORY = "action:shuffle:category:"
    const val ACTION_SINGERS = "action:singers"
    private const val TRACK = "track:"
    const val MAX_RECENTS = 50
    private val playlistId = Regex("[a-zA-Z0-9_]+")
    private const val UNKNOWN_ARTIST = "Unknown artist"

    data class ArtistGroup(val id: String, val name: String, val songs: List<Kept>)
    data class ResumePlan(val songs: List<Kept>, val startIndex: Int, val positionMs: Long)
    sealed class ArtistArt {
        data class Singer(val path: String) : ArtistArt()
        data class Song(val song: Kept) : ArtistArt()
        object Card : ArtistArt()
    }

    /** Whether a song has its own thumbnail (downloaded locally, or listed on the website). */
    fun hasSongThumb(k: Kept): Boolean =
        k.thumb != null || "thumb.jpg" in k.md5 || (!k.pinned && k.md5.isEmpty())

    /** Stable hue (0..359) matching static/app.js artHue() for songs/artists without photos. */
    fun artHue(seed: String): Int {
        var h = 0
        var i = 0
        while (i < seed.length) {
            val cp = Character.codePointAt(seed, i)
            h = (h * 31 + cp) % 360
            i += Character.charCount(cp)
        }
        return if (h < 0) h + 360 else h
    }

    /** First meaningful letter or digit for a fallback card medallion (handles Persian & Latin). */
    fun monogram(primary: String, fallback: String = ""): String {
        for (source in listOf(primary, fallback)) {
            var i = 0
            while (i < source.length) {
                val cp = Character.codePointAt(source, i)
                if (Character.isLetterOrDigit(cp)) {
                    val ch = String(Character.toChars(cp))
                    return if (cp < 128) ch.uppercase(java.util.Locale.ROOT) else ch
                }
                i += Character.charCount(cp)
            }
        }
        return ""
    }

    /** Short artwork version tag so Android Auto refreshes cached art when a real photo appears. */
    fun songArtTag(k: Kept): String = when {
        k.thumb != null -> "t-${k.thumb!!.lastModified()}"
        "thumb.jpg" in k.md5 -> "m-${k.md5["thumb.jpg"]!!.take(8)}"
        k.singerPicture.isNotBlank() -> "s-${k.singerPicture.substringAfterLast('/').removeSuffix(".jpg")}"
        !k.pinned && k.md5.isEmpty() -> "legacy"
        else -> "card"
    }

    /**
     * Picks the best song cover for a Home category tile: prefers a real song thumbnail, then a
     * singer portrait, and avoids reusing an image already shown on another category tile.
     */
    fun pickCategoryArtSong(songs: List<Kept>, usedKeys: MutableSet<String>): Kept? {
        val freshThumb = songs.firstOrNull { hasSongThumb(it) && "song:${it.id}" !in usedKeys }
        if (freshThumb != null) { usedKeys += "song:${freshThumb.id}"; return freshThumb }
        val freshSinger = songs.firstOrNull { it.singerPicture.isNotBlank() && "singer:${it.singerPicture}" !in usedKeys }
        if (freshSinger != null) { usedKeys += "singer:${freshSinger.singerPicture}"; return freshSinger }
        return songs.firstOrNull { hasSongThumb(it) } ?: songs.firstOrNull { it.singerPicture.isNotBlank() }
    }

    /** Picks the best artwork for an Artists-tab entry: singer portrait, else song thumbnail, else card. */
    fun pickArtistArt(group: ArtistGroup): ArtistArt {
        val singerPic = group.songs.firstOrNull { it.singerPicture.isNotBlank() }?.singerPicture
        if (singerPic != null) return ArtistArt.Singer(singerPic)
        val withThumb = group.songs.firstOrNull { hasSongThumb(it) }
        if (withThumb != null) return ArtistArt.Song(withThumb)
        return ArtistArt.Card
    }

    /** Parse stored comma-separated recent song IDs (most recent first). */
    fun parseRecents(raw: String?): List<String> =
        raw?.split(",")?.map { it.trim() }?.filter { it.isNotEmpty() }?.distinct().orEmpty()

    /** Record `songId` as just played, moving it to the front. */
    fun recordRecent(existing: List<String>, songId: String): List<String> =
        (listOf(songId) + existing.filter { it != songId }).take(MAX_RECENTS)

    fun serializeRecents(ids: List<String>): String = ids.joinToString(",")

    /** The server and car both require a permutation of all sections and slots. */
    fun homeOrder(raw: String, defaults: String): List<String>? = raw.split(' ').takeIf {
        it.first().endsWith(':') && it.sorted() == defaults.split(' ').sorted()
    }

    fun homeSlot(key: String): String = when {
        key.startsWith("playlist-") -> "playlists"
        key.startsWith("lang:") -> "languages"
        key.startsWith("artist:") -> "spotlight"
        else -> key
    }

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

    /** Some controllers replace the item by its queue ID instead of seeking.
     * Library selections carry a folder prefix and voice searches have a query. */
    fun radioTarget(queue: List<String>, requested: List<String>, index: Int, search: Boolean): Int? {
        if (search || requested.isEmpty() || requested.any { isSelection(it) || it !in queue }) return null
        val target = requested.getOrNull(index) ?: requested.singleOrNull() ?: return null
        return queue.indexOf(target)
    }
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
