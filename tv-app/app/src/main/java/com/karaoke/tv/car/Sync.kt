package com.karaoke.tv.car

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONException
import org.json.JSONObject

/**
 * Brings songs from the web player (the website karaoke/web.py publishes to) onto the phone, and
 * keeps them up to date: each file is asked for with the ETag it had, so a song that didn't
 * change costs a "not modified" answer per file. A file is written next to its place and moved
 * there once complete, so a broken download never leaves half a song.
 */
class Sync(private val store: Store, private val web: Web) {
    private fun host(site: String) = site.removePrefix("https://").removePrefix("http://")

    /** The website's songs (catalog.json). Kept songs that are no longer there are marked. */
    fun catalog(site: String): JSONObject {
        val out = ByteArrayOutputStream()
        val got = try {
            web.get("$site/catalog.json", null) { it.copyTo(out) }
        } catch (e: IOException) {
            throw CarError("Can't reach ${host(site)}. Check the internet connection.", e)
        }
        if (got.status == 404) throw CarError("${host(site)} has no songs yet, or it is not a Karaoke web player.")
        if (got.status != 200) throw CarError("${host(site)} answered with error ${got.status}. Try again later.")
        val catalog = try {
            JSONObject(out.toString("UTF-8")).also { it.getJSONArray("songs") }
        } catch (e: JSONException) {
            throw CarError("${host(site)} is not a Karaoke web player.", e)
        }
        val ordered = songIdList(catalog)
        store.setSite(site, catalog.optJSONObject("settings"), ordered)
        val there = ordered.toSet()
        store.markGone(store.songs().map { it.id }.filter { it !in there }.toSet())
        return catalog
    }

    /** Download a song of the catalog, or bring a kept one up to date. True if anything changed. */
    fun keep(site: String, song: JSONObject): Boolean {
        val id = song.getString("id")
        if (!ID.matches(id)) throw CarError("The website listed a song with a strange name; it was skipped.")
        val title = song.optString("title")
        val dir = store.dir(id)
        val isNew = store.song(id) == null
        dir.mkdirs()
        val files = mutableMapOf<String, String>()
        var changed = false
        try {
            for ((name, path) in listOf("song.json" to "/songs/$id.json",
                    "instrumental.mp3" to "/media/$id/instrumental.mp3",
                    "vocals.mp3" to "/media/$id/vocals.mp3", "thumb.jpg" to "/media/$id/thumb.jpg")) {
                val target = File(dir, name)
                val had = store.etag(id, name)?.takeIf { target.isFile }
                val part = File(dir, "$name.part")
                val got = web.get(site + path, had) { input -> part.outputStream().use { input.copyTo(it) } }
                when {
                    got.status == 304 && had != null -> files[name] = had
                    got.status == 200 -> {
                        if (!part.renameTo(target)) throw CarError("Can't save “$title” on this phone (is it full?).")
                        files[name] = got.etag ?: ""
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
        store.saved(id, title, song.optString("artist"), song.optDouble("duration", 0.0), files)
        return changed
    }

    companion object {
        private val ID = Regex("\\w+")
        fun songIdList(catalog: JSONObject): List<String> {
            val songs = catalog.getJSONArray("songs")
            return (0 until songs.length()).map { songs.getJSONObject(it).getString("id") }
        }
        fun songIds(catalog: JSONObject): Set<String> = songIdList(catalog).toSet()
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
