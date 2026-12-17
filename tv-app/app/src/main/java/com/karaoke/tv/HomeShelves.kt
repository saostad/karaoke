package com.karaoke.tv

import com.karaoke.tv.TvHome.Group

/** Adapt the page's catalogue, playlists and in-progress cards to native TV shelves. */
object HomeShelves {
    private val varietySeed = kotlin.random.Random.nextInt() // stable through catalogue refreshes
    const val PICKS = "picks"
    const val ARTIST = "artist:"
    const val LIBRARY = "library"

    fun build(source: List<Group>, filtered: Boolean, day: Int, recent: List<String> = emptyList()): List<Group> {
        val songs = source.firstOrNull { it.key == LIBRARY }?.songs?.filter { it.ready }.orEmpty()
        if (filtered || songs.isEmpty()) return source
        val history = source.firstOrNull { it.key == "again" }?.songs?.map { it.id } ?: recent
        val playlists = source.filter { it.playlist }.associateBy { it.key }
        val rows = Discovery.rows(songs, day, history, playlists.values.map { Discovery.Row(it.key, it.title, it.songs) },
            varietySeed = varietySeed)
        return buildList {
            for (row in rows) {
                if (row.key == LIBRARY) addAll(source.filter { it.key == "busy" })
                add(playlists[row.key] ?: Group(row.key, row.title, "", false, row.songs))
            }
        }
    }
}
