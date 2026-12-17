package com.karaoke.tv

import java.util.Calendar

/** The same daily rotation and category rules as homeRows in home.js. Input is newest first. */
object Discovery {
    interface Track {
        val id: String
        val artist: String
        val seconds: Double
        val video: Boolean
        val language: String
        val cover: Boolean
    }

    data class Row<T>(val key: String, val title: String, val songs: List<T>)

    fun today(): Int {
        val cal = Calendar.getInstance()
        return ((cal.timeInMillis + cal.timeZone.getOffset(cal.timeInMillis)) / 86_400_000L).toInt()
    }

    fun <T : Track> rows(songs: List<T>, day: Int, recent: List<String>,
                         playlists: List<Row<T>>, audioOnly: Boolean = false, varietySeed: Int = 0): List<Row<T>> {
        if (songs.isEmpty()) return emptyList()
        val byId = songs.associateBy { it.id }
        val sorted = songs.sortedBy { it.id }
        val covers = sorted.filter { it.video || it.cover }
        val pool = if (covers.size >= 5) covers else sorted
        fun rotate(list: List<T>): List<T> {
            val start = day % list.size
            return list.drop(start) + list.take(start)
        }
        val daily = rotate(pool).distinctBy { it.artist.trim().lowercase().ifEmpty { it.id } }.take(5)
        val artists = songs.filter { it.artist.isNotBlank() }.groupBy { it.artist.trim().lowercase() }
            .map { (key, tracks) -> Row("artist:$key", tracks.first().artist.trim(), tracks) }
            .sortedWith(compareByDescending<Row<T>> { it.songs.size }.thenBy { it.key })
        val featured = artists.filter { it.songs.size >= 4 }
        val candidates = featured.filter { group -> group.songs.any { it.video } }.ifEmpty { featured }
        val spotlight = if (candidates.isEmpty()) null else candidates[day % candidates.size]
        val videos = songs.filter { it.video }
        val short = songs.filter { it.seconds > 0 && it.seconds < 180 }
        val quick = songs.filter { it.seconds > 0 && it.seconds <= 240 }
        // Same seeded shuffle and first-screen diversity weights as home.js.
        val singers = songs.associate { it.id to it.artist.trim().lowercase().ifEmpty { it.id } }
        val shown = mutableMapOf<String, Int>()
        val leading = mutableMapOf<String, Int>()
        fun varied(key: String, tracks: List<T>): List<T> {
            val list = tracks.sortedBy { it.id }.toMutableList()
            var seed = day xor varietySeed
            for (ch in key) seed = seed * 31 + ch.code
            for (i in list.lastIndex downTo 1) {
                seed = seed * 1664525 + 1013904223
                val j = (((seed.toLong() and 0xffffffffL) * (i + 1)) ushr 32).toInt()
                java.util.Collections.swap(list, i, j)
            }
            val used = mutableMapOf<String, Int>()
            var last: String? = null
            for (i in 0 until minOf(20, list.size)) {
                var best = i
                var lowest = Int.MAX_VALUE
                for (j in i until list.size) {
                    val id = list[j].id
                    val who = singers.getValue(id)
                    val score = 8 * (shown[id] ?: 0) + 4 * (used[who] ?: 0) +
                        (if (last == who) 6 else 0) + (if (i < 5) leading[who] ?: 0 else 0)
                    if (score < lowest) { best = j; lowest = score }
                    if (score == 0) break
                }
                java.util.Collections.swap(list, i, best)
                last = singers.getValue(list[i].id)
                used[last] = (used[last] ?: 0) + 1
            }
            return list
        }
        return buildList {
            fun row(key: String, title: String, tracks: List<T>) {
                if (tracks.isEmpty()) return
                add(Row(key, title, tracks))
                tracks.take(20).forEachIndexed { i, track ->
                    shown[track.id] = (shown[track.id] ?: 0) + if (i < 5) 2 else 1
                    val who = singers[track.id] ?: track.id
                    if (i < 5) leading[who] = (leading[who] ?: 0) + 1
                }
            }
            row("picks", "Pick of the day", daily)
            row("again", "Sing again", recent.distinct().mapNotNull(byId::get).take(20))
            row("new", "Recently added", songs.take(20))
            if (spotlight != null) row(spotlight.key, spotlight.title, spotlight.songs.sortedByDescending { it.video })
            if (videos.isNotEmpty()) {
                row("videos", if (audioOnly) "From music videos" else "Music videos", varied("videos", videos))
                row("audio", "Audio tracks", varied("audio", songs.filterNot { it.video }))
            }
            playlists.forEach { row(it.key, it.title, it.songs) }
            row("short", "Under 3 minutes", varied("short", short))
            if (quick.size != short.size) row("quick", "Quick sings", varied("quick", quick))
            row("long", "Epic classics", varied("long", songs.filter { it.seconds >= 300 }))
            if (songs.size > 1) row("mix", "Rediscover", varied("mix", sorted).take(20))
            val languages = songs.filter { it.language.isNotBlank() }.groupBy { it.language }
            for ((name, tracks) in languages.toSortedMap()) {
                if (tracks.size < songs.size) row("lang:$name", name, varied("lang:$name", tracks))
            }
            row("library", "All songs", songs)
            if (!audioOnly) addAll(artists.filter { it !== spotlight })
        }
    }
}
