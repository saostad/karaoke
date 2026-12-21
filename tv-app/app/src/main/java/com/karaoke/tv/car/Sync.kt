package com.karaoke.tv.car

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONException
import org.json.JSONObject

/**
 * A copy of a song's file the phone already has (a song played in the car: [CarCache]), so
 * downloading it for offline use doesn't fetch it again. True if `to` now holds it.
 */
fun interface Cached {
    fun copy(id: String, name: String, md5: String, to: File): Boolean
}

/**
 * Brings songs from the web player (the website karaoke/web.py publishes to) onto the phone, and
 * keeps them up to date: the song list gives each file's MD5 (the website's ETag), so a song that
 * didn't change costs nothing; from an older website, each file is asked for with the ETag it
 * had (a "not modified" answer). A file is written next to its place and moved there once
 * complete, so a broken download never leaves half a song.
 */
class Sync(private val store: Store, private val web: Web, private val cached: Cached = Cached { _, _, _, _ -> false }) {
    private fun host(site: String) = site.removePrefix("https://").removePrefix("http://")

    /**
     * Ask the website for its songs (catalog.json) with the ETag of the list last seen: true if
     * it changed (then saved, and kept songs no longer there are marked), false if not.
     */
    fun refresh(site: String, forPhone: Boolean = false): Boolean {
        val out = ByteArrayOutputStream()
        // Android Auto also needs the original catalog for the presenter's recordings.
        val had = store.listedEtag(site)?.takeUnless { store.catalog() == null }
        val got = try {
            web.get("$site/catalog.json", had) { it.copyTo(out) }
        } catch (e: IOException) {
            throw CarError("Can't reach ${host(site)}. Check the internet connection.", e)
        }
        if (got.status == 304 && had != null) {
            if (!forPhone && store.site != site) store.setSite(site, null)
            return false
        }
        if (got.status == 404) throw CarError("${host(site)} has no songs yet, or it is not a Karaoke web player.")
        if (got.status != 200) throw CarError("${host(site)} answered with error ${got.status}. Try again later.")
        val catalog = try {
            JSONObject(out.toString("UTF-8")).also {
                it.getJSONArray("songs")
                // Validate the station before replacing the playable offline catalog.
                RadioSlot.read(it.optJSONObject("radio")?.optJSONArray("schedule"))
                it.optJSONObject("radio")?.optJSONObject("fades")?.let { fades ->
                    for (id in fades.keys()) {
                        val cue = fades.getJSONArray(id)
                        if (cue.length() != 2 || cue.getLong(0) < 0 || cue.getLong(1) <= cue.getLong(0))
                            throw JSONException("Invalid radio fade")
                    }
                }
            }
        } catch (e: JSONException) {
            throw CarError("${host(site)} is not a Karaoke web player.", e)
        }
        val listed = listedOf(catalog)
        val ordered = listed.map { it.id }
        if (listed.size != catalog.getJSONArray("songs").length()) throw CarError("The song list is incomplete.")
        synchronized(store) {
            // A phone refresh may finish after a different site was selected for Android Auto.
            if (forPhone && store.site != site) return false
            store.setSite(site, catalog.optJSONObject("settings"), ordered)
            store.setListed(site, got.etag, listed, out.toByteArray(),
                catalog.optJSONObject("radio")?.optJSONArray("schedule"),
                catalog.optJSONObject("radio")?.optJSONObject("fades"))
            val there = ordered.toSet()
            store.markGone(store.songs().map { it.id }.filter { it !in there }.toSet())
        }
        return true
    }

    /** The website's songs, newest first (asked again only if they changed). */
    fun catalog(site: String): List<Listed> {
        refresh(site)
        return store.listed(site)
    }

    /** Download a song of the website, or bring a kept one up to date. True if anything changed. */
    fun keep(site: String, song: Listed): Boolean {
        val id = song.id
        if (!ID.matches(id)) throw CarError("The website listed a song with a strange name; it was skipped.")
        val title = song.title
        val dir = store.dir(id)
        val isNew = store.song(id) == null
        dir.mkdirs()
        val files = mutableMapOf<String, String>()
        var changed = false
        val known = song.md5.isNotEmpty() // a website that lists each file's MD5
        try {
            for ((name, path) in FILES.map { (n, p) -> n to p.replace("{id}", id) }) {
                val target = File(dir, name)
                val had = store.etag(id, name)?.takeIf { target.isFile }
                val want = song.md5[name]
                if (known && want == null && name == "thumb.jpg") { changed = target.delete() || changed; continue } // no picture
                if (want != null && had != null && sameFile(had, want)) { files[name] = had; continue }
                val part = File(dir, "$name.part")
                if (want != null && cached.copy(id, name, want, part)) {
                    if (!part.renameTo(target)) throw CarError("Can't save “$title” on this phone (is it full?).")
                    files[name] = "\"$want\""
                    changed = true
                    continue
                }
                val got = web.get(site + path, had) { input -> part.outputStream().use { input.copyTo(it) } }
                when {
                    got.status == 304 && had != null -> files[name] = had
                    got.status == 200 -> {
                        if (!part.renameTo(target)) throw CarError("Can't save “$title” on this phone (is it full?).")
                        files[name] = got.etag ?: want?.let { "\"$it\"" } ?: ""
                        changed = true
                    }
                    got.status == 404 && name == "thumb.jpg" -> changed = target.delete() || changed // no picture
                    got.status == 404 -> throw CarError("“$title” is no longer on ${host(site)}.")
                    else -> throw CarError("${host(site)} answered with error ${got.status} for “$title”. Try again later.")
                }
            }
        } catch (e: Exception) {
            dir.listFiles { f -> f.name.endsWith(".part") }?.forEach { it.delete() }
            if (isNew) dir.deleteRecursively()
            if (e is CarError) throw e
            if (e is IOException) throw CarError("“$title” was not downloaded: the connection broke. Try again.", e)
            throw e
        }
        store.saved(id, title, song.artist, song.duration, files, song.language, song.video, song.cover, song.singerPicture, song.mood)
        return changed
    }

    companion object {
        private val ID = Regex("\\w+")
        /** A song's files on the phone, and where each is on the website. */
        val FILES = listOf("song.json" to "/songs/{id}.json", "instrumental.mp3" to "/media/{id}/instrumental.mp3",
            "vocals.mp3" to "/media/{id}/vocals.mp3", "thumb.jpg" to "/media/{id}/thumb.jpg")

        /** The website's songs; one it lists oddly is left out (the rest still play). */
        fun listedOf(catalog: JSONObject): List<Listed> {
            val songs = catalog.getJSONArray("songs")
            val names = mutableMapOf<String, String>()
            catalog.optJSONArray("languages")?.let { languages ->
                for (i in 0 until languages.length()) {
                    val lang = languages.optJSONObject(i) ?: continue
                    names[lang.optString("code")] = lang.optString("name")
                }
            }
            return (0 until songs.length()).mapNotNull { i ->
                songs.optJSONObject(i)?.let { runCatching { Listed.of(it, names) }.getOrNull() }?.takeIf { ID.matches(it.id) }
            }
        }

        /** Whether an ETag the website gave is the file with this MD5. */
        fun sameFile(etag: String, md5: String) = etag.removePrefix("W/").trim('"').equals(md5, ignoreCase = true)
    }
}

/** The website over HTTP(S). */
class HttpWeb(private val connectMs: Int, private val readMs: Int, private val agent: String) : Web {
    override fun get(url: String, etag: String?, body: (java.io.InputStream) -> Unit): Fetched {
        val c = URL(url).openConnection() as HttpURLConnection
        try {
            c.connectTimeout = connectMs
            c.readTimeout = readMs
            c.setRequestProperty("User-Agent", agent)
            if (etag != null) c.setRequestProperty("If-None-Match", etag)
            val status = c.responseCode
            if (status == 200) c.inputStream.use(body)
            return Fetched(status, c.getHeaderField("ETag"))
        } finally {
            c.disconnect()
        }
    }
}
