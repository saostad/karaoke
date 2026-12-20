package com.karaoke.tv.car

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.exoplayer.ExoPlayer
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
        var music: List<LongRange>? = null
        var theme: Sound? = null
        var ready = false
        var quiet = false // nothing is said: the next song comes as without the radio
        var sounds: List<Sound> = emptyList()
    }

    private class Talk(val plan: Plan, var over: Boolean, val from: Long, val mix: RadioMix)

    private val res = context.resources
    private val checkMs = res.getInteger(R.integer.car_radio_check_ms).toLong()
    private val rampMs = res.getInteger(R.integer.car_radio_ramp_ms).toLong()
    private val planAheadMs = res.getInteger(R.integer.car_radio_plan_ahead_seconds) * 1000L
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
    private var opened = false
    private var told = false // the presenter couldn't speak: said once a radio session
    private var voice: ExoPlayer? = null
    private var bed: ExoPlayer? = null
    private val heard = mutableSetOf<String>()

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
                if (on) {
                    val intro = mediaItem?.mediaId == OPENING_ID
                    exo.pauseAtEndOfMediaItems = !intro
                    if (intro) {
                        opened = true
                        screen.showOnAir(Shown(rules.name, "On air"))
                    } else if (opened && breaks == 0) screen.showOnAir(null)
                }
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (on && !playWhenReady && reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) ended()
            }
        })
    }

    /** Queue the mixed intro as a normal playable item. Pause, skip and audio focus
     * work before the first song too. Resolve its cached file off the playback thread. */
    fun prepareOpening(song: String, ready: (MediaItem?) -> Unit) {
        val site = store.site
        val name = rules.name
        io.execute {
            val item = try {
                manifestNow().opening(song)?.let { key ->
                    val file = clip(site, key)
                    require(length(file) > 0)
                    MediaItem.Builder().setMediaId(OPENING_ID).setUri(Uri.fromFile(file))
                        .setMediaMetadata(MediaMetadata.Builder().setTitle(name).setIsPlayable(true).build())
                        .build()
                }
            } catch (e: Exception) {
                Log.e(LOG, "Radio intro unavailable, starting first song (fallback=true)", e)
                main.post { if (on) tell("Intro unavailable. Starting the first song.") }
                null
            }
            main.post { ready(item) }
        }
    }

    /** Radio on: the breaks count from the first song. */
    fun start() {
        if (on) stop()
        on = true
        opened = false
        told = false
        heard.clear()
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
        if (!exo.isPlaying || exo.currentMediaItem == null || exo.currentMediaItem?.mediaId == OPENING_ID) return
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

    /** Keep a natural outro when it lasts. Otherwise use only the current instrumental,
     * from the same downloaded file or Media3 cache that played the song. */
    private fun startBed(t: Talk) {
        val theme = t.plan.theme
        val item = theme?.let { MediaItem.fromUri(Uri.fromFile(it.file)) } ?: exo.currentMediaItem ?: return
        val length = exo.duration.takeIf { it > 0 } ?: 0
        val offset = theme?.let { t.mix.stationOffset(it.ms) }
            ?: t.mix.bedStart(length, if (t.over) 0 else length - t.from, t.plan.music) ?: return
        val files = DefaultDataSource.Factory(context, CarCache.streaming(context))
        val source = ProgressiveMediaSource.Factory(files).createMediaSource(item)
        bed = ExoPlayer.Builder(context)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(), false)
            .build().apply {
                volume = 0f
                repeatMode = Player.REPEAT_MODE_ONE
                addListener(object : Player.Listener {
                    override fun onPlayerError(error: PlaybackException) {
                        if (talking !== t) return
                        Log.e(LOG, "Radio instrumental unavailable, using original ending (fallback=true, song=${t.plan.song})", error)
                        stopBed()
                        screen.showOnAir(Shown(rules.name, "Instrumental unavailable. Using the original ending."))
                        screen.changed()
                    }
                })
                setMediaSource(source, offset)
                prepare()
                play()
            }
    }

    private fun stopBed() {
        bed?.release()
        bed = null
    }

    private fun duck(t: Talk) {
        val v = voice ?: return
        val index = v.currentMediaItemIndex
        val pos = v.currentPosition
        val layer = bed
        val level = t.mix.gain(index, pos, layer != null)
        if (layer != null) layer.volume = level
        if (!t.over) exo.volume = when {
            layer == null -> level
            index == 0 -> (1f - pos.toFloat() / t.mix.parts.first().ms).coerceIn(0f, 1f)
            else -> 0f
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
        val mix = RadioMix(rules, p.sounds.map { it.what to it.ms })
        val sources = mix.parts.map { part ->
            if (part.sound == null) silence(part.ms)
            else files.createMediaSource(MediaItem.fromUri(Uri.fromFile(p.sounds[part.sound].file)))
        }
        val t = Talk(p, over, exo.currentPosition, mix)
        talking = t
        p.sounds.firstOrNull { it.what == "story" }?.let { heard.add(it.file.name) }
        main.removeCallbacks(clearNotice)
        screen.showOnAir(Shown("● ${rules.name}", "Next: " + listOf(next.title, next.artist).filter { it.isNotBlank() }.joinToString(" · ")))
        screen.changed()
        v.setMediaSources(sources)
        v.prepare()
        startBed(t)
        v.play()
        main.removeCallbacks(tick)
        main.post(tick)
        return true
    }

    private fun silence(ms: Long) = SilenceMediaSource(ms * 1000)

    private fun stopTalk() {
        talking = null
        stopBed()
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
        val alreadyHeard = heard.toSet()
        val playedOpening = opened
        val rules = rules
        val site = store.site
        if (next == null || io.isShutdown) { p.ready = true; p.quiet = true; return p }
        io.execute {
            var weatherLeftOut = false
            val sounds = try {
                val radio = manifestNow()
                if (!radio.on) throw CarError("the radio is off on the web player")
                val info = radio.songs[song]
                p.music = info?.music
                if (info?.musicError == true) main.post {
                    if (plan === p) tell("Music levels unavailable. Using the song length.")
                }
                val weather = if (RadioPlan.weatherDue(p.n, rules)) try { weather(site) } catch (e: Exception) {
                    Log.w(LOG, "fallback: the radio leaves the weather out, it can't be read (site=$site, fallback=true): ${e.message}")
                    weatherLeftOut = true
                    null
                } else null
                val now = Calendar.getInstance()
                val said = RadioPlan.clips(p.n, song, next, radio, rules,
                    now.get(Calendar.HOUR_OF_DAY), now.get(Calendar.MINUTE), weather, heard = alreadyHeard, opened = playedOpening)
                if (said.isEmpty()) throw CarError("the presenter's voice isn't ready yet")
                radio.bed(p.n)?.let { key ->
                    try {
                        val file = clip(site, key)
                        p.theme = Sound("music", file, length(file).also { require(it > 0) })
                    } catch (e: Exception) {
                        Log.e(LOG, "Station music unavailable, using song instrumental (fallback=true)", e)
                        main.post { if (plan === p) tell("Station music unavailable. Using song music.") }
                    }
                }
                said.map {
                    val file = clip(site, it.clip)
                    Sound(it.what, file, length(file))
                }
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

    companion object {
        const val OPENING_ID = "radio-opening"
        private const val LOG = "KaraokeCar"
        private const val PREF_BREAKS = "radio_breaks"
        private val CLIP = Regex("[0-9a-f]{16}[.]mp3")
    }
}
