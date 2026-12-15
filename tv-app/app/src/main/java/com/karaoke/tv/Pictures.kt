package com.karaoke.tv

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.util.LruCache
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * The songs' and singers' pictures for the TV's home screen (TvHome), read from the Karaoke
 * server in the background and kept in memory, each made only as large as it is shown.
 */
object Pictures {
    private const val LOG = "KaraokeTV"
    private val main = Handler(Looper.getMainLooper())
    private val readers = Executors.newFixedThreadPool(3)
    private val cache = object : LruCache<String, Bitmap>((Runtime.getRuntime().maxMemory() / 1024 / 6).toInt()) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount / 1024
    }
    private val waiting = HashMap<String, MutableList<(Bitmap?) -> Unit>>()
    private val missing = HashSet<String>() // the server has none (a song without a picture)

    private fun key(url: String, width: Int) = "$width $url"

    /** The picture at [url] at least [width] pixels wide, if it was read already. */
    fun get(url: String, width: Int): Bitmap? = cache.get(key(url, width))

    /** The server has no picture there. */
    fun isMissing(url: String) = url in missing

    /** Read the picture, then [done] (on the main thread) with it, or null if there is none. */
    fun load(url: String, width: Int, done: (Bitmap?) -> Unit) {
        val k = key(url, width)
        cache.get(k)?.let { done(it); return }
        if (url in missing) { done(null); return }
        waiting[k]?.let { it += done; return }
        waiting[k] = mutableListOf(done)
        readers.execute {
            val bitmap = try { read(url, width) } catch (e: Exception) {
                Log.w(LOG, "could not read the picture $url: ${e.message}")
                null
            }
            main.post {
                if (bitmap != null) cache.put(k, bitmap)
                waiting.remove(k)?.forEach { it(bitmap) }
            }
        }
    }

    private fun read(url: String, width: Int): Bitmap? {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = 5000
        c.readTimeout = 10000
        val bytes = try {
            if (c.responseCode == 404) {
                main.post { missing += url }
                return null
            }
            if (c.responseCode != 200) return null
            c.inputStream.use { it.readBytes() }
        } finally {
            c.disconnect()
        }
        val size = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, size)
        var sample = 1
        while (size.outWidth / (sample * 2) >= width) sample *= 2
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.RGB_565 // photos: half the memory, no visible change
        })
    }
}
