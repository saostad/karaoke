package com.karaoke.tv

import android.content.Context
import android.net.Uri
import android.util.Log
import android.webkit.WebResourceResponse
import com.karaoke.tv.car.CarCache
import com.karaoke.tv.car.HttpWeb
import com.karaoke.tv.car.Kept
import com.karaoke.tv.car.Sync
import com.karaoke.tv.car.carStore
import java.io.File
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONArray
import org.json.JSONObject

/** The offline player has its own origin. Only APK assets can supply its executable code.
 * WebView calls intercept on worker threads, including for the first catalogue read. */
class PhoneLibrary(private val context: Context) {
    companion object {
        const val ORIGIN = "https://karaoke.invalid"
        private val MEDIA = Regex("/media/(\\w+)/(instrumental[.]mp3|vocals[.]mp3|thumb[.]jpg|levels)")
        private val SONG = Regex("/songs/(\\w+)[.]json")
        private val SINGER = Regex("/singers/[a-zA-Z0-9_.-]+[.]jpg")
        private val RADIO = Regex("/radio/([0-9a-f]{16}[.]mp3)")
        private const val AGENT = "Karaoke-Android"
    }

    private val store = carStore(context)
    private val recent = File(context.filesDir, "phone-songs.json")
    @Volatile private var webCurrent: File? = null
    private val client = HttpWeb(5000, 15000, AGENT)

    // Home supplies only display fields. Never copy server paths or use a home list to
    // change what counts as a published or downloaded Android Auto song.
    fun remember(json: String) {
        val data = JSONObject(json)
        if (!data.has("songs")) return
        val tmp = File.createTempFile("phone-songs", ".tmp", context.filesDir)
        try {
            tmp.writeText(json)
            if (!tmp.renameTo(recent)) throw java.io.IOException("Can't update the phone library")
            webCurrent = null
        } finally { tmp.delete() }
    }

    /** Returns the source to show on the page. A failed refresh leaves the last list intact. */
    fun refresh(): Pair<String, Boolean> {
        val site = store.site
        if (site.isBlank()) return "Cached" to false
        Sync(store, client).refresh(site, forPhone = true)
        if (store.site != site) return "Cached" to false
        val full = store.catalog()
        val changed = full != webCurrent
        // A 304 still confirms this list is newer than an intervening home snapshot.
        if (full != null && recent.lastModified() > full.lastModified()) full.setLastModified(System.currentTimeMillis())
        webCurrent = full
        return "Web" to changed
    }

    private fun catalog(): WebResourceResponse {
        val full = store.catalog()
        if (recent.isFile && (full == null || (full != webCurrent && recent.lastModified() > full.lastModified()))) {
            return file("application/json", recent)
        }
        if (full != null) return file("application/json", full)
        // Upgrade from an Android Auto cache that predates the full search index.
        val songs = JSONArray()
        for (k in store.library()) songs.put(JSONObject().put("id", k.id).put("title", k.title)
            .put("artist", k.artist).put("duration", k.duration).put("language", k.language)
            .put("source_video", k.video).put("cover", k.cover))
        return json(JSONObject().put("songs", songs).put("settings", store.playerSettings))
    }

    private fun track(id: String): Kept? = store.find(id) ?: store.site.takeIf { it.isNotEmpty() }?.let {
        // A home-only snapshot may predate the first public catalogue download.
        Kept(id, "", "", 0.0, false, store.dir(id), pinned = false)
    }

    fun intercept(uri: Uri): WebResourceResponse? {
        if (uri.scheme != "https" || uri.authority != "karaoke.invalid") return null
        val path = uri.path ?: return missing()
        return try {
            when {
                path == "/" -> {
                    val html = context.assets.open("index.html").bufferedReader().use { it.readText() }
                        .replace("<html lang=\"en\">", "<html lang=\"en\" data-mode=\"web\">")
                        .lineSequence().filterNot { it.contains("https://fonts.") }.joinToString("\n")
                    response("text/html", html.byteInputStream())
                }
                path == "/catalog.json" -> catalog()
                SONG.matches(path) -> {
                    val k = track(path.substringAfterLast('/').removeSuffix(".json")) ?: return missing()
                    json(CarCache.songJson(context, store.site, k) ?: return missing())
                }
                MEDIA.matches(path) -> {
                    val k = track(path.split('/')[2]) ?: return missing()
                    when (val name = path.substringAfterLast('/')) {
                        // Never queue network artwork ahead of discovery or the first list.
                        "thumb.jpg" -> {
                            val site = if (webCurrent == null) "" else store.site
                            file("image/jpeg", CarCache.thumb(context, site, k) ?: return missing())
                        }
                        "levels" -> remote(path, "application/octet-stream")
                        else -> {
                            val (input, size) = CarCache.stream(context, store.site, k, name)
                            response("audio/mpeg", input, size)
                        }
                    }
                }
                SINGER.matches(path) -> if (webCurrent == null) missing() else remote(path, "image/jpeg")
                path == "/weather" -> remote(path, "application/json")
                RADIO.matches(path) -> radio(path.substringAfterLast('/')) ?: missing()
                else -> {
                    val type = when (path) {
                        "/app.js", "/car-layout.js", "/home.js", "/radio.js", "/visuals.js", "/web.js" -> "text/javascript"
                        "/style.css" -> "text/css"
                        "/icon.svg" -> "image/svg+xml"
                        "/app-icon.png" -> "image/png"
                        "/backgrounds-aurora.jpg", "/backgrounds-pulse.jpg",
                        "/backgrounds-glow.jpg", "/backgrounds-stars.jpg" -> "image/jpeg"
                        "/manifest.webmanifest" -> "application/manifest+json"
                        else -> return missing()
                    }
                    response(type, context.assets.open(path.drop(1)))
                }
            }
        } catch (e: Exception) {
            if (!path.endsWith(".jpg")) Log.w("KaraokeTV", "Phone player couldn't read $path: ${e.message}")
            missing()
        }
    }

    /** What the radio's presenter says: kept on the phone, as another sentence has another name. */
    private fun radio(name: String): WebResourceResponse? {
        val dir = File(context.cacheDir, "radio")
        val kept = File(dir, name)
        if (!kept.isFile) {
            if (store.site.isBlank()) return null
            dir.mkdirs()
            val part = File.createTempFile("radio", ".part", dir)
            try {
                val got = client.get("${store.site}/radio/$name", null) { input ->
                    part.outputStream().use { input.copyTo(it) }
                }
                if (got.status != 200) return null
                if (!part.renameTo(kept)) throw java.io.IOException("Can't save on this phone (is it full?)")
            } finally { part.delete() }
        }
        return file("audio/mpeg", kept)
    }

    private fun remote(path: String, type: String): WebResourceResponse {
        if (store.site.isBlank()) return missing()
        val c = URL(store.site + path).openConnection() as HttpURLConnection
        c.connectTimeout = 4000
        c.readTimeout = 8000
        c.setRequestProperty("User-Agent", AGENT)
        if (c.responseCode != 200) { c.disconnect(); return missing() }
        return response(type, c.inputStream, c.contentLengthLong)
    }

    private fun json(data: JSONObject) = response("application/json", data.toString().byteInputStream())
    private fun file(type: String, file: File) = response(type, file.inputStream(), file.length())
    private fun missing() = WebResourceResponse("text/plain", "utf-8", 404, "Unavailable", emptyMap(), null)
    private fun response(type: String, input: InputStream, size: Long = -1): WebResourceResponse {
        val headers = mutableMapOf("Cache-Control" to "no-store", "X-Content-Type-Options" to "nosniff")
        if (size > 0) headers["Content-Length"] = size.toString()
        return WebResourceResponse(type, if (type.startsWith("text/")) "utf-8" else null, 200, "OK", headers, input)
    }
}
