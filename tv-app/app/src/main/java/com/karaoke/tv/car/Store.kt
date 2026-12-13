package com.karaoke.tv.car

import java.io.File
import java.io.IOException
import java.io.InputStream
import org.json.JSONArray
import org.json.JSONObject

/** A problem the person with the phone can act on; the message says what. */
class CarError(message: String, cause: Throwable? = null) : Exception(message, cause)

/** A song kept on the phone for the car. `gone`: no longer on the website (still kept). */
data class Kept(val id: String, val title: String, val artist: String, val duration: Double,
                val gone: Boolean, val dir: File, val savedAt: Long = 0L) {
    val instrumental get() = File(dir, "instrumental.mp3")
    val vocals get() = File(dir, "vocals.mp3")
    val song get() = File(dir, "song.json")
    val thumb get() = File(dir, "thumb.jpg").takeIf { it.isFile }
}

/**
 * The songs kept on the phone (<root>/<id>/: song.json, the two stems, the picture) and
 * index.json: the website they came from, its player settings, and each song with the ETag of
 * each file, so checking for changes costs a "not modified" answer per file.
 */
class Store(private val root: File) {
    private val indexFile = File(root, "index.json")
    private var readAt = -1L
    private var cached = JSONObject()

    /** The index as saved: the car's player sees the songs the phone's screen just downloaded. */
    private val index: JSONObject
        @Synchronized get() {
            val at = indexFile.lastModified()
            if (at != readAt) { cached = read(); readAt = at }
            return cached
        }

    private fun read(): JSONObject = try {
        if (indexFile.isFile) JSONObject(indexFile.readText()) else JSONObject()
    } catch (e: Exception) {
        throw CarError("The list of songs on this phone can't be read. Download them again.", e)
    }

    @Synchronized private fun write(next: JSONObject) {
        root.mkdirs()
        val tmp = File(root, "index.json.part")
        tmp.writeText(next.toString())
        if (!tmp.renameTo(indexFile)) throw CarError("Can't save the list of songs on this phone (is it full?).")
        cached = next
        readAt = indexFile.lastModified()
    }

    val site: String get() = index.optString("site", "")
    val rules: LyricRules get() = LyricRules.from(index.optJSONObject("settings"))

    private fun songsJson() = index.optJSONObject("songs") ?: JSONObject()

    /** Songs in newest-first order: catalog order when synced, else most recently downloaded first. */
    fun songs(): List<Kept> {
        val all = songsJson()
        val order = mutableMapOf<String, Int>()
        index.optJSONArray("order")?.let { arr ->
            for (i in 0 until arr.length()) order[arr.optString(i)] = i
        }
        return all.keys().asSequence().map { id -> kept(id, all.getJSONObject(id)) }
            .sortedWith(compareBy<Kept>(
                { order[it.id] ?: Int.MAX_VALUE },
                { -(if (it.savedAt > 0L) it.savedAt else it.dir.lastModified()) },
                { it.title.lowercase() }
            )).toList()
    }

    fun song(id: String): Kept? = songsJson().optJSONObject(id)?.let { kept(id, it) }

    private fun kept(id: String, o: JSONObject) = Kept(id, o.optString("title"), o.optString("artist"),
        o.optDouble("duration", 0.0), o.optBoolean("gone"), File(root, id), o.optLong("saved_at", 0L))

    fun etag(id: String, file: String): String? =
        songsJson().optJSONObject(id)?.optJSONObject("files")?.optString(file)?.takeIf { it.isNotEmpty() }

    /** The website these songs come from, its player settings, and its newest-first song order. */
    @Synchronized fun setSite(site: String, settings: JSONObject?, order: List<String>? = null) {
        val next = JSONObject(index.toString()).put("site", site)
        if (settings != null) next.put("settings", settings)
        if (order != null) next.put("order", JSONArray(order))
        write(next)
    }

    /** A song is now on the phone, with these files (name: ETag). */
    @Synchronized fun saved(id: String, title: String, artist: String, duration: Double,
                            files: Map<String, String>) {
        val next = JSONObject(index.toString())
        val songs = next.optJSONObject("songs") ?: JSONObject().also { next.put("songs", it) }
        val prevSavedAt = songs.optJSONObject(id)?.optLong("saved_at", 0L)?.takeIf { it > 0L }
        songs.put(id, JSONObject().put("title", title).put("artist", artist)
            .put("duration", duration).put("saved_at", prevSavedAt ?: System.currentTimeMillis())
            .put("files", JSONObject(files)))
        write(next)
    }

    /** These kept songs are no longer on the website (true), or are again (false). */
    @Synchronized fun markGone(ids: Set<String>) {
        val next = JSONObject(index.toString())
        val songs = next.optJSONObject("songs") ?: return
        for (id in songs.keys()) songs.getJSONObject(id).put("gone", id in ids)
        write(next)
    }

    @Synchronized fun remove(id: String) {
        val next = JSONObject(index.toString())
        next.optJSONObject("songs")?.remove(id)
        write(next)
        File(root, id).deleteRecursively()
    }

    /** The bytes the kept songs take. */
    fun bytes(): Long = root.walkTopDown().filter { it.isFile }.sumOf { it.length() }

    fun dir(id: String) = File(root, id)
}

/** One answer from the website: its status and ETag; `body` was given the bytes if 200. */
data class Fetched(val status: Int, val etag: String?)

/** The website, as the downloads see it (tests give a fake one). */
fun interface Web {
    /** GET url (If-None-Match: etag); on 200 the body goes to `body`. */
    @Throws(IOException::class)
    fun get(url: String, etag: String?, body: (InputStream) -> Unit): Fetched
}
