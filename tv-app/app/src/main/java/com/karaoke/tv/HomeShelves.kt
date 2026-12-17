package com.karaoke.tv

import com.karaoke.tv.TvHome.Group
import com.karaoke.tv.TvHome.Song

/** Build discovery rows from the server's newest-first library, even on older servers. */
object HomeShelves {
    const val PICKS = "picks"
    const val ARTIST = "artist:"
    const val LIBRARY = "library"

    fun build(source: List<Group>, filtered: Boolean, day: Int, recent: List<String> = emptyList()): List<Group> {
        val library = source.firstOrNull { it.key == LIBRARY } ?: return source
        val songs = library.songs.filter { it.ready }
        if (filtered || songs.isEmpty()) return source
        fun row(key: String, title: String, items: List<Song>) = Group(key, title, "", false, items)
        val artists = songs.filter { it.artist.isNotBlank() }
            .groupBy { it.artist.trim().lowercase() }
            .map { (key, tracks) -> row(ARTIST + key, tracks.first().artist.trim(), tracks) }
            .sortedWith(compareByDescending<Group> { it.songs.size }.thenBy { it.key })
        // Stable across refreshes, independent of the server moving the last played song to the front.
        val covers = songs.filter { it.video || it.alt.isNotEmpty() }
        val pool = (if (covers.size >= 5) covers else songs).sortedBy { it.id }
        val offset = day % pool.size
        val daily = (pool.drop(offset) + pool.take(offset)).distinctBy {
            it.artist.trim().lowercase().ifEmpty { it.id }
        }.take(5)
        val featured = artists.filter { it.songs.size >= 4 }
        val candidates = featured.filter { group -> group.songs.any { it.video } }.ifEmpty { featured }
        val spotlight = if (candidates.isEmpty()) null else candidates[day % candidates.size]
        val videos = songs.filter { it.video }
        val short = songs.filter { (it.duration.substringBefore(':').toIntOrNull() ?: 3) < 3 }
        return buildList {
            add(row(PICKS, "Pick of the day", daily))
            add(row("new", "Recently added", songs.take(20)))
            if (spotlight != null) add(row(spotlight.key, spotlight.title, spotlight.songs.sortedByDescending { it.video }))
            val again = source.firstOrNull { it.key == "again" }
            if (again != null) add(again)
            else if (recent.isNotEmpty()) {
                val byId = songs.associateBy { it.id }
                val matches = recent.distinct().mapNotNull(byId::get)
                if (matches.isNotEmpty()) add(row("again", "Sing again", matches))
            }
            if (videos.isNotEmpty() && videos.size < songs.size) {
                val start = day % videos.size
                add(row("videos", "Music videos", videos.drop(start) + videos.take(start)))
            }
            addAll(source.filter { it.playlist })
            if (short.isNotEmpty() && short.size < songs.size) add(row("short", "Under 3 minutes", short))
            addAll(source.filter { it.key == "busy" })
            if (songs.size > 20) add(row(LIBRARY, "All songs", songs))
            addAll(artists.filter { it !== spotlight })
        }
    }
}
