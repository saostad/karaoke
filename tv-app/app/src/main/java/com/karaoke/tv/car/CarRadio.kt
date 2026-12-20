package com.karaoke.tv.car

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.source.SilenceMediaSource
import com.karaoke.tv.R
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.Calendar
import java.util.concurrent.Executors
import kotlin.math.roundToInt
import org.json.JSONObject

/**
 * Dorna Radio in the car, as on the other screens (static/app.js, static/radio.js): songs one
 * after another, and when a song's last line is sung, the music goes down, the presenter speaks
 * (the sentences karaoke/radio.py made, from the website) and the next song starts. The rules of
 * what is said are [RadioPlan]'s; this plays them over the car's player.
 */
@OptIn(UnstableApi::class)
class CarRadio(
    private val context: Context,
    private val exo: ExoPlayer,
    private val store: Store,
    private val screen: LyricsPlayer,
    private val web: Web,
    private val changed: () -> Unit, // on or off: the car's buttons show it
) : LyricsPlayer.Radio {
    private class Sound(val what: String, val file: File, val ms: Long)

    /** A break: what is said between this song and the next, loaded ahead. */
    private class Plan(val n: Int, val song: String, val next: String?) {
        var ready = false
        var quiet = false // nothing is said: the next song comes as without the radio
        var sounds: List<Sound> = emptyList()
    }

    private class Talk(val plan: Plan, var over: Boolean, val from: Long, val startedAt: Long, val totalMs: Long)

    private val res = context.resources
    private val checkMs = res.getInteger(R.integer.car_radio_check_ms).toLong()
    private val rampMs = res.getInteger(R.integer.car_radio_ramp_ms).toLong()
    private val planAheadMs = res.getInteger(R.integer.car_radio_plan_ahead_seconds) * 1000L
    private val duckMs = res.getInteger(R.integer.car_radio_duck_ms).toLong()
    private val gapMs = res.getInteger(R.integer.car_radio_gap_ms).toLong()
    private val fadeOutMs = res.getInteger(R.integer.car_radio_fade_out_ms).toLong()
    private val noticeMs = res.getInteger(R.integer.car_radio_notice_ms).toLong()
    private val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val clips = File(context.cacheDir, "radio") // shared with the phone's player (PhoneLibrary)
    private var manifest: Pair<String, RadioManifest>? = null // catalog file → its radio (io thread)

    var on = false
        private set
    private var plan: Plan? = null
    private var talking: Talk? = null
    private var resume: Plan? = null // paused while the presenter spoke after the song
    private var endedWaiting = false // the song ended before its break was ready
    private var told = false // the presenter couldn't speak: said once a radio session
    private var voice: ExoPlayer? = null

    val rules: RadioRules get() = RadioRules.from(store.playerSettings)

    private val tick = object : Runnable {
        override fun run() {
            if (!on) return
            check()
            main.postDelayed(this, if (talking != null) rampMs else checkMs)
        }
    }
    private val clearNotice = Runnable { if (talking == null) screen.showOnAir(null) }

    init {
        exo.addListener(object : Player.Listener {
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                if (talking != null) stopTalk()
                exo.volume = 1f
                plan = null; resume = null; endedWaiting = false
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (on && !playWhenReady && reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) ended()
            }
        })
    }

    /** Radio on: the songs are queued already; the breaks count from the first. */
    fun start() {
        on = true
        told = false
        breaks = 0
        exo.pauseAtEndOfMediaItems = true // the presenter may go on after a song: it waits for her
        main.removeCallbacks(tick)
        main.post(tick)
        changed()
    }

    fun stop() {
        if (!on) return
        on = false
        main.removeCallbacks(tick)
        main.removeCallbacks(clearNotice)
        if (talking != null) stopTalk()
        exo.volume = 1f
        plan = null; resume = null; endedWaiting = false
        exo.pauseAtEndOfMediaItems = false
        screen.showOnAir(null)
        screen.changed()
        changed()
    }

    fun release() {
        stop()
        io.shutdown()
        voice?.release()
        voice = null
    }

    private var breaks: Int
        get() = prefs.getInt(PREF_BREAKS, 0)
        set(value) { prefs.edit().putInt(PREF_BREAKS, value).apply() }

    // ---------- LyricsPlayer.Radio: Play and Pause while only the presenter speaks ----------
    override fun sounding() = talking?.over == true

    override fun setPlay(play: Boolean): Boolean {
        if (!on) return false
        val t = talking
        if (!play && t?.over == true) { stopTalk(); resume = t.plan; return true }
        val r = resume
        if (play && r != null) {
            resume = null
            if (!startTalk(r, over = true)) go(r)
            return true
        }
        return false
    }

    // ---------- when the presenter speaks ----------
    private fun check() {
        val t = talking
        if (t != null && !t.over && (!exo.isPlaying || exo.currentPosition < t.from - 1000)) {  // paused, or moved back
            stopTalk()
            exo.volume = 1f
            return
        }
        if (t != null) { duck(t); return }
        if (!exo.isPlaying || exo.currentMediaItem == null) return
        val duration = exo.duration.takeIf { it != C.TIME_UNSET && it > 0 } ?: return
        val at = screen.lyricsNow()?.talkAt(rules.talkAfter, duration / 1000.0)?.let { (it * 1000).toLong() }
        val position = exo.currentPosition
        if (plan == null && position >= (at ?: duration) - planAheadMs) plan = planBreak()
        val p = plan ?: return
        if (at != null && position >= at && p.ready && !p.quiet) startTalk(p, over = false)
    }

    /** The song ended (the player waits at its end): the presenter goes on, or starts, then the next. */
    private fun ended() {
        val t = talking
        if (t != null) { t.over = true; screen.changed(); return }
        val p = plan ?: planBreak().also { plan = it }
        if (p.ready) { if (!startTalk(p, over = true)) go(p) } else endedWaiting = true
    }

    /** The music under the presenter: down as she starts, away with her last sentence. */
    private fun duck(t: Talk) {
        if (t.over) return
        val level = rules.musicLevel / 100f
        val e = SystemClock.elapsedRealtime() - t.startedAt
        exo.volume = when {
            e < duckMs -> 1f + (level - 1f) * e / duckMs
            e < t.totalMs - fadeOutMs -> level
            else -> level * ((t.totalMs - e).toFloat() / fadeOutMs).coerceIn(0f, 1f)
        }
    }

    private fun startTalk(p: Plan, over: Boolean): Boolean {
        val next = p.next?.let { store.find(it) }
        if (p.sounds.isEmpty() || next == null) { if (!over) p.quiet = true; return false }
        val v = voice ?: ExoPlayer.Builder(context)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_SPEECH).build(), false) // the song's player has the focus
            .build().also { made ->
                voice = made
                made.addListener(object : Player.Listener {
                    override fun onPlaybackStateChanged(state: Int) {
                        val t = talking ?: return
                        if (state == Player.STATE_ENDED) go(t.plan)
                    }

                    override fun onPlayerError(error: PlaybackException) {
                        val t = talking ?: return
                        Log.e(LOG, "the radio presenter stopped; the next song plays (song=${t.plan.song})", error)
                        tell("The presenter stopped. The next song plays.")
                        go(t.plan)
                    }
                })
            }
        val files = ProgressiveMediaSource.Factory(DefaultDataSource.Factory(context))
        val sources = mutableListOf<MediaSource>(silence(duckMs))
        var total = duckMs
        for (s in p.sounds) {
            sources += files.createMediaSource(MediaItem.fromUri(Uri.fromFile(s.file)))
            total += s.ms
            if (s.what != "chime") { sources += silence(gapMs); total += gapMs }
        }
        val t = Talk(p, over, exo.currentPosition, SystemClock.elapsedRealtime(), total)
        talking = t
        main.removeCallbacks(clearNotice)
        screen.showOnAir(Shown("● ${rules.name}", "Next: " + listOf(next.title, next.artist).filter { it.isNotBlank() }.joinToString(" · ")))
        screen.changed()
        v.setMediaSources(sources)
        v.prepare()
        v.play()
        main.removeCallbacks(tick)
        main.post(tick)
        return true
    }

    private fun silence(ms: Long) = SilenceMediaSource(ms * 1000)

    private fun stopTalk() {
        talking = null
        voice?.run { stop(); clearMediaItems() }
        screen.showOnAir(null)
        screen.changed()
    }

    /** The break is over: the next song, from its start. */
    private fun go(p: Plan) {
        stopTalk()
        breaks = p.n + 1
        if (exo.hasNextMediaItem()) {
            exo.seekToNextMediaItem()
            exo.play()
        }
        exo.volume = 1f
    }

    /** Says on the car's screen what the radio can't do, once a radio session. */
    private fun tell(text: String) {
        if (told || talking != null) return
        told = true
        screen.showOnAir(Shown(rules.name, text))
        main.removeCallbacks(clearNotice)
        main.postDelayed(clearNotice, noticeMs)
    }

    // ---------- what is said: loaded ahead, off the car's thread ----------
    private fun planBreak(): Plan {
        val index = exo.currentMediaItemIndex
        val song = exo.currentMediaItem?.mediaId.orEmpty()
        val next = if (exo.hasNextMediaItem()) exo.getMediaItemAt(index + 1).mediaId else null
        val p = Plan(breaks, song, next)
        val rules = rules
        val site = store.site
        if (next == null || io.isShutdown) { p.ready = true; p.quiet = true; return p }
        io.execute {
            var weatherLeftOut = false
            val sounds = try {
                val radio = manifestNow()
                if (!radio.on) throw CarError("the radio is off on the web player")
                val weather = if (RadioPlan.weatherDue(p.n, rules)) try { weather(site) } catch (e: Exception) {
                    Log.w(LOG, "fallback: the radio leaves the weather out, it can't be read (site=$site, fallback=true): ${e.message}")
                    weatherLeftOut = true
                    null
                } else null
                val now = Calendar.getInstance()
                val said = RadioPlan.clips(p.n, song, next, radio, rules,
                    now.get(Calendar.HOUR_OF_DAY), now.get(Calendar.MINUTE), weather)
                if (said.isEmpty()) throw CarError("the presenter's voice isn't ready yet")
                said.map { Sound(it.what, clip(site, it.clip), 0L) }.map { Sound(it.what, it.file, length(it.file)) }
            } catch (e: Exception) {
                Log.w(LOG, "fallback: the radio goes on without its presenter (song=$song, fallback=true): ${e.message}")
                main.post { tell("No presenter now: ${(e as? CarError)?.message ?: "the web player can't be reached"}.") }
                emptyList()
            }
            main.post {
                p.sounds = sounds
                p.quiet = sounds.isEmpty()
                p.ready = true
                if (weatherLeftOut) tell("The radio couldn't get the weather, so it leaves it out.")
                if (plan === p && endedWaiting) {
                    endedWaiting = false
                    if (!startTalk(p, over = true)) go(p)
                }
            }
        }
        return p
    }

    /** The radio's sentences from the website's song list, read again when it changes. */
    private fun manifestNow(): RadioManifest {
        val file = store.catalog() ?: throw CarError("the web player's song list isn't on this phone yet")
        val key = "${file.name}:${file.lastModified()}"
        manifest?.let { (k, m) -> if (k == key) return m }
        val m = RadioManifest.from(JSONObject(file.readText()).optJSONObject("radio"))
        manifest = key to m
        return m
    }

    /** A sentence: kept on the phone (its name changes with what it says). */
    private fun clip(site: String, name: String): File {
        if (!CLIP.matches(name)) throw CarError("the web player listed a strange radio file")
        val kept = File(clips, name)
        if (kept.isFile) return kept
        clips.mkdirs()
        val part = File.createTempFile("radio", ".part", clips)
        try {
            val got = web.get("$site/radio/$name", null) { input -> part.outputStream().use { input.copyTo(it) } }
            if (got.status != 200) throw CarError("a sentence is missing on the web player (error ${got.status})")
            if (!part.renameTo(kept)) throw CarError("this phone can't keep the presenter's sentences (is it full?)")
            return kept
        } finally { part.delete() }
    }

    private fun length(file: File): Long {
        val r = MediaMetadataRetriever()
        try {
            r.setDataSource(file.path)
            return r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
                ?: throw CarError("a sentence of the presenter can't be read")
        } finally { r.release() }
    }

    private fun weather(site: String): RadioWeather {
        val out = ByteArrayOutputStream()
        val got = web.get("$site/weather", null) { it.copyTo(out) }
        if (got.status != 200) throw CarError("the weather answered with error ${got.status}")
        val o = JSONObject(out.toString("UTF-8"))
        return RadioWeather(o.getString("sky"), o.getDouble("temp").roundToInt())
    }

    private companion object {
        const val LOG = "KaraokeCar"
        const val PREF_BREAKS = "radio_breaks"
        val CLIP = Regex("[0-9a-f]{16}[.]mp3")
    }
}
