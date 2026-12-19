package com.karaoke.tv.car

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONObject

/**
 * Songs played in Android Auto count in the Library's play counts on the computer, as on every
 * other device: a song counts once it has played [afterMs] (30 s, as app.js counts), or to near
 * its end if it is shorter. The website keeps each play (POST /played, karaoke/cloudflare/worker.js)
 * until the computer counts it.
 */
class PlayCounter(private val afterMs: Long) {
    private var song: String? = null
    private var heard = 0L
    private var counted = false

    /** The same song starts again (it was picked again, or repeats): it may count again. */
    fun restart(songId: String?) { song = songId; heard = 0L; counted = false }

    /**
     * [elapsedMs] went by with [songId] the song, [playing] or not. Returns the song when this
     * makes it count (once each time it is played).
     */
    fun tick(songId: String?, playing: Boolean, elapsedMs: Long, durationMs: Long): String? {
        if (songId != song) restart(songId)
        if (songId == null || counted || !playing) return null
        heard += elapsedMs.coerceIn(0L, MAX_STEP_MS)
        val need = if (durationMs > 0) minOf(afterMs, maxOf(1000L, durationMs - 2000L)) else afterMs
        if (heard < need) return null
        counted = true
        return songId
    }

    private companion object {
        const val MAX_STEP_MS = 65_000L // a long gap (the phone slept) counts as at most this
    }
}

/** Sends a play to the website: the HTTP status, or IOException without a connection. */
fun interface PlaySender {
    @Throws(IOException::class)
    fun send(site: String, songId: String, atMs: Long): Int
}

/**
 * The plays not on the website yet, kept on the phone (a car often has no internet), oldest first:
 * "id@ms" separated by commas, in [load]/[save]. Each is sent with when it was played.
 */
class PlaysOutbox(private val load: () -> String?, private val save: (String) -> Unit, private val most: Int = 500) {
    data class Play(val songId: String, val atMs: Long)

    @Synchronized fun waiting(): List<Play> = (load() ?: "").split(',').mapNotNull { e ->
        val at = e.substringAfterLast('@', "").toLongOrNull() ?: return@mapNotNull null
        Play(e.substringBeforeLast('@'), at)
    }

    @Synchronized fun add(songId: String, atMs: Long) = keep(waiting() + Play(songId, atMs))

    private fun keep(plays: List<Play>) = save(plays.takeLast(most).joinToString(",") { "${it.songId}@${it.atMs}" })

    /**
     * Send the waiting plays: each the website took (or refused for good: a song it no longer
     * has) is done; at the first that can't be sent now, the rest wait for the next time.
     * Returns how many the website took.
     */
    fun send(site: String, sender: PlaySender): Int {
        if (site.isEmpty()) return 0
        var took = 0
        for (p in waiting()) {
            val status = try { sender.send(site, p.songId, p.atMs) } catch (e: IOException) { return took }
            if (status >= 500 || status == 429) return took
            if (status in 200..299) took++
            synchronized(this) { keep(waiting().filterNot { it == p }) }
        }
        return took
    }
}

/** [PlaySender] over HTTP. */
class HttpPlaySender(private val connectMs: Int, private val readMs: Int, private val agent: String,
                     private val device: String = "car") : PlaySender {
    override fun send(site: String, songId: String, atMs: Long): Int {
        val c = URL("$site/played").openConnection() as HttpURLConnection
        try {
            c.connectTimeout = connectMs
            c.readTimeout = readMs
            c.requestMethod = "POST"
            c.doOutput = true
            c.setRequestProperty("User-Agent", agent)
            c.setRequestProperty("Content-Type", "application/json")
            val body = JSONObject().put("id", songId).put("device", device).put("at", atMs).toString()
            c.outputStream.use { it.write(body.toByteArray()) }
            return c.responseCode
        } finally {
            c.disconnect()
        }
    }
}
