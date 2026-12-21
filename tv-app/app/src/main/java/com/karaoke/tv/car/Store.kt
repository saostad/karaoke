package com.karaoke.tv.car

import com.karaoke.tv.Discovery
import java.io.File
import java.io.IOException
import java.io.InputStream
import org.json.JSONArray
import org.json.JSONObject

/** A problem the person with the phone can act on; the message says what. */
class CarError(message: String, cause: Throwable? = null) : Exception(message, cause)

/** Compact audio mood profile extracted from levels.bin for DJ matching. */
data class Mood(
    val energy: Int,
    val bass: Int,
    val punch: Int,
    val bright: Int,
    val vocal: Int,
    val tempo: Int,
    val rhythm: Int,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("e", energy).put("b", bass).put("p", punch)
        .put("h", bright).put("v", vocal).put("t", tempo).put("r", rhythm)

    companion object {
        fun of(o: JSONObject?): Mood? {
            if (o == null || !o.has("e") || !o.has("t")) return null
            return Mood(
                energy = o.optInt("e", 50).coerceIn(0, 100),
                bass = o.optInt("b", 50).coerceIn(0, 100),
                punch = o.optInt("p", 20).coerceIn(0, 100),
                bright = o.optInt("h", 50).coerceIn(0, 100),
                vocal = o.optInt("v", 50).coerceIn(0, 100),
                tempo = o.optInt("t", 100).coerceIn(65, 165),
                rhythm = o.optInt("r", 30).coerceIn(0, 100),
            )
        }
    }
}

/**
 * A song for the car. `pinned`: downloaded on the phone for offline use (Songs for the car);
 * otherwise it is on the website and streams when played (then kept in [CarCache]).
 * `gone`: a downloaded song that is no longer on the website (still kept).
 * `md5`: each file's MD5 as the website lists it (also its ETag there); empty from older websites.
 */
data class Kept(override val id: String, val title: String, override val artist: String, val duration: Double,
                val gone: Boolean, val dir: File, val savedAt: Long = 0L,
                val pinned: Boolean = true, val md5: Map<String, String> = emptyMap(),
                override val language: String = "", override val video: Boolean = false,
                override val cover: Boolean = false, val singerPicture: String = "",
                val mood: Mood? = null) : Discovery.Track {
    override val seconds get() = duration
    val instrumental get() = File(dir, "instrumental.mp3")
    val vocals get() = File(dir, "vocals.mp3")
    val song get() = File(dir, "song.json")
    val thumb get() = File(dir, "thumb.jpg").takeIf { it.isFile }
}

/** A song as the website lists it (catalog.json), with each file's MD5. */
data class Listed(val id: String, val title: String, val artist: String, val duration: Double,
                  val md5: Map<String, String> = emptyMap(),
                  val language: String = "", val video: Boolean = false, val cover: Boolean = false,
                  val singerPicture: String = "", val mood: Mood? = null) {
    fun toJson(): JSONObject = JSONObject().put("id", id).put("title", title).put("artist", artist)
        .put("duration", duration).put("md5", JSONObject(md5))
        .put("language", language).put("source_video", video).put("cover", cover)
        .put("singer_picture", singerPicture)
        .apply { if (mood != null) put("mood", mood.toJson()) }

    companion object {
        private val SINGER_PICTURE = Regex("/singers/[a-zA-Z0-9_.-]+[.]jpg")

        fun of(o: JSONObject, languages: Map<String, String> = emptyMap()): Listed {
            val m = o.optJSONObject("md5")
            val md5 = m?.keys()?.asSequence()?.associateWith { m.optString(it) }?.filterValues { it.isNotEmpty() }
            val singerPicture = if (o.isNull("singer_picture")) ""
                else o.optString("singer_picture").trim().takeIf { SINGER_PICTURE.matches(it) } ?: ""
            // Android's optString can turn JSON null into a singer called "null".
            return Listed(o.getString("id"), o.optString("title"), if (o.isNull("artist")) "" else o.optString("artist"),
                o.optDouble("duration", 0.0), md5 ?: emptyMap(),
                if (o.isNull("language")) "" else o.optString("language").let { languages[it] ?: it },
                o.optBoolean("source_video"), o.optBoolean("cover") || singerPicture.isNotEmpty(),
                singerPicture, Mood.of(o.optJSONObject("mood")))
        }
    }
}

/**
 * The songs kept on the phone (<root>/<id>/: song.json, the two stems, the picture) and
 * index.json: the website they came from, its player settings, and each song with the ETag of
 * each file, so checking for changes costs a "not modified" answer per file.
 * library.json: the website's whole song list as last seen (and its ETag), so the car lists
 * every song on the website, and asking again costs a "not modified" answer.
 */
class Store(private val root: File) {
    private val indexFile = File(root, "index.json")
    private val libraryFile = File(root, "library.json")
    private var readAt = -1L
    private var cached = JSONObject()
    private var libraryReadAt = -1L
    private var libraryCached = JSONObject()
    private var writes = 0 // in this process: also a change within the files' clock tick
    private var mergedFor = Triple(-2L, -2L, -1)
    private var merged: List<Kept> = emptyList()
    private var mergedById: Map<String, Kept> = emptyMap()

    /** The index as saved: the car's player sees the songs the phone's screen just downloaded. */
    private val index: JSONObject
        @Synchronized get() {
            val at = indexFile.lastModified()
            if (at != readAt) { cached = read(); readAt = at }
            return cached
        }

    /** The website's song list as last seen (empty if never, or unreadable: it is asked for again). */
    private val library: JSONObject
        @Synchronized get() {
            val at = libraryFile.lastModified()
            if (at != libraryReadAt) {
                libraryCached = try {
                    if (libraryFile.isFile) JSONObject(libraryFile.readText()) else JSONObject()
                } catch (e: Exception) {
                    JSONObject()
                }
                libraryReadAt = at
            }
            return libraryCached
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
        writes++
    }

    val site: String get() = index.optString("site", "")
    val playerSettings: JSONObject get() = index.optJSONObject("settings") ?: JSONObject()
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
        o.optDouble("duration", 0.0), o.optBoolean("gone"), File(root, id), o.optLong("saved_at", 0L),
        language = o.optString("language"), video = o.optBoolean("source_video"), cover = o.optBoolean("cover"),
        singerPicture = o.optString("singer_picture"), mood = Mood.of(o.optJSONObject("mood")))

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
                            files: Map<String, String>, language: String = "",
                            video: Boolean = false, cover: Boolean = false, singerPicture: String = "",
                            mood: Mood? = null) {
        val next = JSONObject(index.toString())
        val songs = next.optJSONObject("songs") ?: JSONObject().also { next.put("songs", it) }
        val prevSavedAt = songs.optJSONObject(id)?.optLong("saved_at", 0L)?.takeIf { it > 0L }
        songs.put(id, JSONObject().put("title", title).put("artist", artist)
            .put("duration", duration).put("saved_at", prevSavedAt ?: System.currentTimeMillis())
            .put("language", language).put("source_video", video).put("cover", cover)
            .put("singer_picture", singerPicture)
            .apply { if (mood != null) put("mood", mood.toJson()) }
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

    /** The website's song list (newest first) if it was last seen on [site]. */
    fun listed(site: String = this.site): List<Listed> {
        val lib = library
        if (site.isEmpty() || lib.optString("site") != site) return emptyList()
        val arr = lib.optJSONArray("songs") ?: return emptyList()
        return (0 until arr.length()).mapNotNull { i -> arr.optJSONObject(i)?.let { runCatching { Listed.of(it) }.getOrNull() } }
    }

    /** The ETag of the song list last seen on [site], to ask whether it changed. */
    fun listedEtag(site: String): String? =
        library.takeIf { it.optString("site") == site && it.optInt("version") == 4 && it.has("songs") &&
            it.has("schedule") && it.has("fades") }?.optString("etag")?.takeIf { it.isNotEmpty() }

    fun radioSchedule(): List<RadioSlot> = RadioSlot.read(library.optJSONArray("schedule"))

    fun radioFade(id: String): SongFade? {
        val cue = library.optJSONObject("fades")?.optJSONArray(id) ?: return null
        return SongFade(cue.getLong(0), cue.getLong(1))
    }

    // Keep the original search index and artwork references for the phone player.
    // The car still parses just the small list. A site change invalidates both.
    @Synchronized fun catalog(): File? {
        if (site.isBlank() || library.optString("site") != site) return null
        val name = library.optString("catalog")
        if (!name.matches(Regex("catalog-[0-9a-f-]+[.]json"))) return null
        return File(root, name).takeIf { it.isFile }
    }

    /** The website's song list, as just seen. */
    @Synchronized fun setListed(site: String, etag: String?, songs: List<Listed>, raw: ByteArray? = null,
                                schedule: JSONArray? = null, fades: JSONObject? = null) {
        root.mkdirs()
        val next = JSONObject().put("version", 4).put("site", site).put("etag", etag ?: "")
            .put("schedule", schedule ?: JSONArray())
            .put("fades", fades ?: JSONObject())
            .put("songs", JSONArray().apply { songs.forEach { put(it.toJson()) } })
        val previous = library.optString("catalog")
        if (raw != null) {
            val file = File(root, "catalog-${java.util.UUID.randomUUID()}.json")
            file.writeBytes(raw)
            next.put("catalog", file.name)
        }
        val tmp = File(root, "library.json.part")
        tmp.writeText(next.toString())
        if (!tmp.renameTo(libraryFile)) throw CarError("Can't save the list of songs on this phone (is it full?).")
        if (previous.matches(Regex("catalog-[0-9a-f-]+[.]json"))) File(root, previous).delete()
        libraryCached = next
        libraryReadAt = libraryFile.lastModified()
        writes++
    }

    /**
     * Every song for the car: the website's (newest first; downloaded ones as kept), then the
     * downloaded songs no longer on the website.
     */
    @Synchronized fun library(): List<Kept> {
        val key = Triple(indexFile.lastModified(), libraryFile.lastModified(), writes)
        if (key == mergedFor) return merged
        val kept = songs().associateBy { it.id }
        val listed = listed()
        val ids = listed.map { it.id }.toSet()
        merged = listed.map { l ->
            val base = kept[l.id] ?: Kept(l.id, l.title, l.artist, l.duration, gone = false, dir = dir(l.id), pinned = false)
            base.copy(artist = l.artist, md5 = l.md5, language = l.language, video = l.video, cover = l.cover,
                singerPicture = l.singerPicture.ifEmpty { base.singerPicture },
                mood = l.mood ?: base.mood)
        } + kept.values.filter { it.id !in ids }
        mergedById = merged.associateBy { it.id }
        mergedFor = key
        return merged
    }

    /** A song for the car by its id: downloaded, or on the website. */
    @Synchronized fun find(id: String): Kept? { library(); return mergedById[id] }

    /** The bytes the kept songs take. */
    fun bytes(): Long = root.walkTopDown().filter { it.isFile && it.parentFile != root }.sumOf { it.length() }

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
