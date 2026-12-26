package com.karaoke.tv.car

import android.content.Context
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceInputStream
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.PlaceholderDataSource
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.ContentMetadata
import androidx.media3.datasource.cache.LeastRecentlyUsedCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import com.karaoke.tv.R
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import org.json.JSONObject

private var sharedStore: Store? = null

/** Where the songs for the car are kept on the phone (one for the app: the car and the screen). */
@Synchronized
fun carStore(context: Context): Store =
    sharedStore ?: Store(File(context.applicationContext.filesDir, "car")).also { sharedStore = it }

/** Downloads for offline use, one at a time (also after the screen that asked closes). */
val carWork: ExecutorService = Executors.newSingleThreadExecutor()

/**
 * The songs played in the car without being downloaded first: streamed from the website and
 * kept here as they play (music and voice in a Media3 cache, by each file's MD5, so a song that
 * changed on the website is fetched again and one that didn't never is), with their lyrics and
 * pictures next to it. Clear frees it all; downloaded songs ([Store]) stay.
 */
@OptIn(UnstableApi::class)
object CarCache {
    private const val LOG = "KaraokeCar"
    private val SINGER_PICTURE = Regex("/singers/([a-zA-Z0-9_.-]+[.]jpg)")
    private val inflight = ConcurrentHashMap<String, Any>()
    private var audio: SimpleCache? = null

    private fun dir(context: Context) = File(context.applicationContext.filesDir, "car-cache")
    private fun metaDir(context: Context) = File(dir(context), "meta")
    private fun singersDir(context: Context) = File(dir(context), "singers")
    private fun cardsDir(context: Context) = File(dir(context), "cards")

    private fun lockFor(key: String): Any = inflight.computeIfAbsent(key) { Any() }

    private fun artWeb(context: Context) = HttpWeb(
        context.resources.getInteger(R.integer.car_art_connect_timeout_ms),
        context.resources.getInteger(R.integer.car_art_read_timeout_ms),
        "Karaoke-Android",
    )

    @Synchronized
    fun audio(context: Context): SimpleCache = audio ?: SimpleCache(
        File(dir(context), "audio"),
        LeastRecentlyUsedCacheEvictor(context.resources.getInteger(R.integer.car_cache_max_mb) * 1_000_000L),
        StandaloneDatabaseProvider(context.applicationContext),
    ).also { audio = it }

    /** A file of a song in the cache: by its MD5, so a changed song is not mistaken for the old one. */
    fun key(id: String, name: String, md5: String?) = "$id/$name/${md5 ?: "latest"}"

    /** A file of a song on the website. */
    fun url(site: String, id: String, name: String): String =
        Sync.FILES.first { it.first == name }.second.replace("{id}", id).let { "$site$it" }

    /** The player's reader for streamed songs: what was played before comes from the phone. */
    fun streaming(context: Context): DataSource.Factory = CacheDataSource.Factory()
        .setCache(audio(context))
        .setUpstreamDataSourceFactory(DefaultHttpDataSource.Factory()
            .setUserAgent("Karaoke-Android")
            .setConnectTimeoutMs(context.resources.getInteger(R.integer.car_connect_timeout_ms))
            .setReadTimeoutMs(context.resources.getInteger(R.integer.car_read_timeout_ms))
            .setAllowCrossProtocolRedirects(true))
        .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)

    /** The phone's WebView reads the same downloaded files and streaming cache as Media3. */
    fun stream(context: Context, site: String, song: Kept, name: String): Pair<java.io.InputStream, Long> {
        val file = if (name == "vocals.mp3") song.vocals else song.instrumental
        if (file.isFile) return file.inputStream() to file.length()
        val spec = DataSpec.Builder().setUri(url(site, song.id, name))
            .setKey(key(song.id, name, song.md5[name])).build()
        val source = streaming(context).createDataSource()
        val input = DataSourceInputStream(source, spec)
        return try {
            input.open()
            input to ContentMetadata.getContentLength(audio(context).getContentMetadata(spec.key!!))
        } catch (e: Exception) {
            input.close()
            throw e
        }
    }

    private fun whole(context: Context, key: String): Boolean {
        val cache = audio(context)
        val length = ContentMetadata.getContentLength(cache.getContentMetadata(key))
        return length > 0 && cache.isCached(key, 0, length)
    }

    /** Whether a song plays without the internet: downloaded, or played to the end before. */
    fun offline(context: Context, k: Kept): Boolean = k.instrumental.isFile ||
        (k.md5.isNotEmpty() && listOf("instrumental.mp3", "vocals.mp3").all { whole(context, key(k.id, it, k.md5[it])) })

    /** Music and vocals must both be in the same cache Media3 will read. */
    fun preload(context: Context, site: String, song: Kept) {
        if (song.instrumental.isFile && song.vocals.isFile) return
        preloadStems { name ->
            if (whole(context, key(song.id, name, song.md5[name]))) null
            else stream(context, site, song, name).first
        }
    }

    /** Downloading a song that was played before: its music and voice come from the cache. */
    fun copier(context: Context) = Cached { id, name, md5, to ->
        if (name != "instrumental.mp3" && name != "vocals.mp3") {
            val meta = File(metaDir(context), "$id/$md5-$name")
            return@Cached meta.isFile && runCatching { meta.copyTo(to, overwrite = true) }.isSuccess
        }
        val key = key(id, name, md5)
        if (!whole(context, key)) return@Cached false
        try {
            val source = CacheDataSource(audio(context), PlaceholderDataSource.INSTANCE)
            source.open(DataSpec.Builder().setUri(Uri.parse(url("https://cache.invalid", id, name))).setKey(key).build())
            try {
                to.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = source.read(buf, 0, buf.size)
                        if (n == C.RESULT_END_OF_INPUT) break
                        out.write(buf, 0, n)
                    }
                }
            } finally {
                source.close()
            }
            true
        } catch (e: Exception) {
            Log.w(LOG, "fallback: a played song is downloaded again, its cached copy can't be read (song=$id, file=$name, fallback=true)", e)
            to.delete()
            false
        }
    }

    /**
     * A small file of a song (its lyrics, its picture) from the phone, else from the website
     * (then kept). Null if the website has none. Blocks: not on the main thread.
     */
    private fun small(context: Context, site: String, k: Kept, name: String, fastArt: Boolean = false): File? {
        val md5 = k.md5[name]
        if (k.md5.isNotEmpty() && md5 == null) return null // the website lists the song without it
        val dir = File(metaDir(context), k.id)
        val file = File(dir, "${md5 ?: "latest"}-$name")
        if (file.isFile) return file
        val none = File(dir, "${md5 ?: "latest"}-$name.none")
        if (none.isFile || site.isEmpty()) return null
        synchronized(lockFor("meta:${k.id}:$name:${md5 ?: "latest"}")) {
            if (file.isFile) return file
            if (none.isFile) return null
            dir.mkdirs()
            val part = File.createTempFile(name, ".part", dir)
            try {
                val web = if (fastArt) artWeb(context) else HttpWeb(
                    context.resources.getInteger(R.integer.car_connect_timeout_ms),
                    context.resources.getInteger(R.integer.car_read_timeout_ms),
                    "Karaoke-Android",
                )
                val got = web.get(url(site, k.id, name), null) { input -> part.outputStream().use { input.copyTo(it) } }
                if (got.status == 404) { none.createNewFile(); return null }
                if (got.status != 200) throw CarError("The website answered with error ${got.status}.")
                // The older copies of this file go; the new one takes their place.
                dir.listFiles { f -> f.name.endsWith("-$name") || f.name.endsWith("-$name.none") }?.forEach { it.delete() }
                if (!part.renameTo(file)) throw CarError("Can't save on this phone (is it full?).")
                return file
            } finally {
                part.delete()
            }
        }
    }

    /** A song's lyrics and timing (songs/<id>.json): downloaded, cached, or from the website. */
    fun songJson(context: Context, site: String, k: Kept): JSONObject? {
        k.song.takeIf { it.isFile }?.let { return JSONObject(it.readText()) }
        return small(context, site, k, "song.json")?.let { JSONObject(it.readText()) }
    }

    /** A song's picture for the car's list: downloaded, cached, or from the website. */
    fun thumb(context: Context, site: String, k: Kept): File? =
        k.thumb ?: small(context, site, k, "thumb.jpg", fastArt = true)

    /** A singer's portrait (/singers/<file>.jpg) cached on disk, coalesced across concurrent car requests. */
    fun singerPicture(context: Context, site: String, path: String): File? {
        val name = SINGER_PICTURE.matchEntire(path)?.groupValues?.get(1) ?: return null
        val dir = singersDir(context)
        val file = File(dir, name)
        if (file.isFile) return file
        val none = File(dir, "$name.none")
        if (none.isFile || site.isEmpty()) return null
        synchronized(lockFor("singer:$name")) {
            if (file.isFile) return file
            if (none.isFile) return null
            dir.mkdirs()
            val part = File.createTempFile("singer", ".part", dir)
            try {
                val got = artWeb(context).get("$site/singers/$name", null) { input ->
                    part.outputStream().use { input.copyTo(it) }
                }
                if (got.status == 404) { none.createNewFile(); return null }
                if (got.status != 200) throw CarError("The website answered with error ${got.status}.")
                if (!part.renameTo(file)) throw CarError("Can't save on this phone (is it full?).")
                return file
            } finally {
                part.delete()
            }
        }
    }

    /** Cached generated fallback cover card for songs, artists, or categories without a photo. */
    fun artCard(context: Context, kind: String, seed: String, primaryLabel: String,
                secondaryLabel: String = "", preferNote: Boolean = false, glyph: String = ""): File =
        cachedArt(context, "v2|$kind|$seed|$primaryLabel|$secondaryLabel|$preferNote|$glyph") { px, quality ->
            CarArtCard.draw(px, quality, seed, primaryLabel, secondaryLabel, preferNote, glyph)
        }

    /** Keep the downloaded original intact for the phone player and offline sync. */
    fun carPhoto(context: Context, source: File): File {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(source.path, bounds)
        val side = minOf(bounds.outWidth, bounds.outHeight)
        if (side <= 0) throw CarError("Unreadable cover photo.")
        // Already square covers can go straight to the car without another lossy encode.
        if (bounds.outWidth == bounds.outHeight && side <= context.resources.getInteger(R.integer.car_art_px)) return source
        return cachedArt(context, "square|${source.path}|${source.lastModified()}|${source.length()}") { px, quality ->
            CarArtCard.square(source, side, px, quality)
        }
    }

    private fun cachedArt(context: Context, key: String, draw: (Int, Int) -> ByteArray): File {
        val px = context.resources.getInteger(R.integer.car_art_px)
        val quality = context.resources.getInteger(R.integer.car_art_jpeg_quality)
        val digest = MessageDigest.getInstance("SHA-256")
            .digest("$px|$quality|$key".toByteArray())
            .joinToString("") { "%02x".format(it) }.take(24)
        val dir = cardsDir(context)
        val file = File(dir, "$digest.jpg")
        if (file.isFile) return file
        synchronized(lockFor("card:$digest")) {
            if (file.isFile) return file
            dir.mkdirs()
            val part = File.createTempFile("card", ".part", dir)
            try {
                part.writeBytes(draw(px, quality))
                if (!part.renameTo(file)) throw CarError("Can't save on this phone (is it full?).")
                return file
            } finally {
                part.delete()
            }
        }
    }

    /** The bytes the played (not downloaded) songs take on the phone. */
    fun bytes(context: Context): Long {
        val extra = listOf(metaDir(context), singersDir(context), cardsDir(context))
            .filter { it.exists() }
            .sumOf { root -> root.walkTopDown().filter { it.isFile }.sumOf { it.length() } }
        return audio(context).cacheSpace + extra
    }

    /** Forget the played songs (downloaded ones stay): they stream from the website again. */
    @Synchronized
    fun clear(context: Context) {
        val cache = audio(context)
        for (key in cache.keys.toList()) {
            try { cache.removeResource(key) } catch (e: Exception) { Log.w(LOG, "a cached song file could not be removed (key=$key)", e) }
        }
        metaDir(context).deleteRecursively()
        singersDir(context).deleteRecursively()
        cardsDir(context).deleteRecursively()
    }
}

/** Read through the cache without allocating a whole audio file. Stop when the queue changes. */
internal fun preloadStems(open: (String) -> java.io.InputStream?) {
    val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
    for (name in listOf("instrumental.mp3", "vocals.mp3")) {
        if (Thread.currentThread().isInterrupted) return
        open(name)?.use { input ->
            while (!Thread.currentThread().isInterrupted) {
                if (input.read(buffer) == -1) break
            }
        }
    }
}
