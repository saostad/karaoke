package com.karaoke.tv.car

import android.content.Context
import android.icu.util.Calendar
import android.icu.util.ULocale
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
import java.util.concurrent.Executors
import kotlin.math.roundToInt
import org.json.JSONObject

/**
 * Dorna Radio in the car, as on the other screens (static/app.js, static/radio.js): songs one
 * after another. Load announcements ahead and play them after the radio fade or
 * Media3's natural end. [RadioPlan] chooses what is said.
 */
@OptIn(UnstableApi::class)
class CarRadio(
    private val context: Context,
    private val exo: ExoPlayer,
    private val store: Store,
    private val screen: LyricsPlayer,
    private val web: Web,
    private val retune: () -> Unit,
    private val changed: () -> Unit, // on or off: the car's buttons show it
) : LyricsPlayer.Radio {
    private class Sound(val what: String, val file: File, val ms: Long)

    /** A break: what is said between this song and the next, loaded ahead. */
    private class Plan(val n: Int, val song: String, val next: String?, val part: String?) {
        var music: List<LongRange>? = null
        var theme: Sound? = null
        var special: Pair<RadioSegment, Sound>? = null
        var segments: List<RadioSegment> = emptyList()
        var forecast = emptyList<Sound>()
        var checkingWeather = false
        var ready = false
        var sounds: List<Sound> = emptyList()
        var times = emptyMap<String, String>()
        val voices = mutableMapOf<String, Sound>()
        fun clock(at: Long): String? {
            val c = Calendar.getInstance().apply { timeInMillis = at }
            return times[RadioPlan.timeClip(c.get(Calendar.HOUR_OF_DAY), c.get(Calendar.MINUTE), times)]
        }
    }

    private class Talk(val plan: Plan, val mix: RadioMix)

    private val res = context.resources
    private val checkMs = res.getInteger(R.integer.car_radio_check_ms).toLong()
    private val rampMs = res.getInteger(R.integer.car_radio_ramp_ms).toLong()
    private val noticeMs = res.getInteger(R.integer.car_radio_notice_ms).toLong()
    private val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val ahead = Executors.newSingleThreadExecutor()
    private val forecast = Executors.newSingleThreadExecutor()
    private var download: java.util.concurrent.Future<*>? = null
    private val clips = File(context.cacheDir, "radio") // shared with the phone's player (PhoneLibrary)
    private var manifest: Pair<String, RadioManifest>? = null // catalog file → its radio (io thread)

    var on = false
        private set
    private var plan: Plan? = null
        set(value) {
            if (value == null) {
                download?.cancel(true)
                download = null
            }
            field = value
        }
    private var talking: Talk? = null
    private var resume: Plan? = null // paused while the presenter spoke after the song
    private var endedWaiting = false // the song ended before its break was ready
    private var opened = false
    private var told = false // the presenter couldn't speak: said once a radio session
    private var voice: ExoPlayer? = null
    private var bed: ExoPlayer? = null
    private val heard = mutableSetOf<String>()
    private var schedule = emptyList<RadioSlot>()
    private var slot: RadioSlot? = null
    val rotation: RadioSlot? get() = if (on) slot else null
    private var greeted: String? = null
    private var fade: SongFade? = null
    private var beforeFade: Float? = null

    val rules: RadioRules get() = RadioRules.from(store.playerSettings)

    private val tick = object : Runnable {
        override fun run() {
            if (!on) return
            check()
            val fading = fade?.let { exo.currentPosition >= it.startMs - checkMs } == true
            main.postDelayed(this, if (talking != null || fading) rampMs else checkMs)
        }
    }
    private val clearNotice = Runnable { if (talking == null) screen.showOnAir(null) }

    init {
        exo.addListener(object : Player.Listener {
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                // Next has already moved the queue. During a break only the song player
                // was paused, so carry the listener's Play intent over to the new song.
                val carryPlay = on && reason == Player.MEDIA_ITEM_TRANSITION_REASON_SEEK && sounding()
                restoreVolume()
                fade = if (on && mediaItem != null) store.radioFade(mediaItem.mediaId) else null
                if (talking != null) stopTalk()
                plan = null; resume = null; endedWaiting = false
                if (on) {
                    schedule = store.radioSchedule()
                    val intro = mediaItem?.mediaId == OPENING_ID
                    exo.pauseAtEndOfMediaItems = !intro
                    if (intro) {
                        opened = true
                        screen.showOnAir(Shown(rules.name, "On air"))
                    } else if (opened && breaks == 0) screen.showOnAir(null)
                    if (carryPlay) exo.play()
                }
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (on && !playWhenReady && reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) ended()
            }

            override fun onPositionDiscontinuity(oldPosition: Player.PositionInfo,
                                                newPosition: Player.PositionInfo, reason: Int) {
                if (!on || reason != Player.DISCONTINUITY_REASON_SEEK ||
                    oldPosition.mediaItemIndex != newPosition.mediaItemIndex) return
                restoreVolume()
                // A deliberate seek beyond the edit plays the rest of the song.
                fade = newPosition.mediaItem?.mediaId?.let(store::radioFade)
                    ?.takeIf { newPosition.positionMs < it.endMs }
            }
        })
    }

    /** Queue the mixed intro as a normal playable item. Pause, skip and audio focus
     * work before the first song too. Resolve its cached file off the playback thread. */
    fun prepareOpening(song: String, ready: (MediaItem?) -> Unit) {
        val site = store.site
        val name = rules.name
        val part = slot?.part
        io.execute {
            val item = try {
                manifestNow().opening(song, part, gregorianMonth(System.currentTimeMillis()))?.let { key ->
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
    fun start(resuming: Boolean = false) {
        if (on) stop()
        on = true
        opened = resuming
        told = false
        heard.clear()
        schedule = store.radioSchedule()
        slot = currentSlot()
        greeted = slot?.part
        if (!resuming) breaks = 0
        exo.pauseAtEndOfMediaItems = true // wait between songs for the presenter
        main.removeCallbacks(tick)
        main.post(tick)
        changed()
    }

    private fun currentSlot() = RadioSlot.at(schedule, Calendar.getInstance().get(Calendar.HOUR_OF_DAY))

    fun songs(all: List<Kept>): List<Kept> {
        val current = slot ?: return all
        val scheduled = current.pool(all).size
        val unique = current.pool(all, whole = true)
        if (scheduled < 2 && scheduled < unique.size) {
            Log.w(LOG, "Too few scheduled songs, using the library (fallback=true, part=${current.part})")
            tell("Too few songs for this time of day. Mixing the full library.")
        }
        return unique
    }

    fun stop() {
        if (!on) return
        on = false
        fade = null
        restoreVolume()
        main.removeCallbacks(tick)
        main.removeCallbacks(clearNotice)
        if (talking != null) stopTalk()
        plan = null; resume = null; endedWaiting = false
        exo.pauseAtEndOfMediaItems = false
        screen.showOnAir(null)
        screen.changed()
        changed()
    }

    fun release() {
        stop()
        io.shutdown()
        ahead.shutdownNow()
        forecast.shutdownNow()
        voice?.release()
        voice = null
    }

    private var breaks: Int
        get() = prefs.getInt(PREF_BREAKS, 0)
        set(value) { prefs.edit().putInt(PREF_BREAKS, value).apply() }

    // ---------- LyricsPlayer.Radio: Play and Pause while only the presenter speaks ----------
    override fun sounding() = talking != null || endedWaiting

    override fun setPlay(play: Boolean): Boolean {
        if (!on) return false
        if (sounding()) {
            if (!play) {
                resume = plan
                endedWaiting = false
                if (talking != null) stopTalk()
            }
            return true
        }
        val r = resume
        if (play && r != null) {
            resume = null
            present(r)
            return true
        }
        return false
    }

    // ---------- when the presenter speaks ----------
    private fun restoreVolume() {
        beforeFade?.let { exo.volume = it }
        beforeFade = null
    }

    private fun check() {
        val t = talking
        if (t != null) {
            val v = voice ?: return
            bed?.volume = t.mix.gain(v.currentMediaItemIndex, v.currentPosition)
            return
        }
        if (!exo.isPlaying || exo.currentMediaItem == null ||
            exo.currentMediaItem?.mediaId == OPENING_ID) return
        updateSlot()
        val duration = exo.duration.takeIf { it != C.TIME_UNSET && it > 0 } ?: return
        val cue = fade?.takeIf { it.endMs < duration && exo.hasNextMediaItem() }
        val position = exo.currentPosition
        if (plan == null && position >= (cue?.endMs ?: duration) - rules.preloadMs) {
            plan = planBreak(((cue?.endMs ?: duration) - position).coerceAtLeast(0))
        }
        if (cue != null && position >= cue.startMs) {
            val level = beforeFade ?: exo.volume.also { beforeFade = it }
            exo.volume = level * cue.gain(position)
            if (position >= cue.endMs) {
                exo.pause()
                ended()
            }
        } else restoreVolume()
    }

    /** Preparing a break is never a reason to start it early. */
    private fun ended() {
        if (sounding()) return
        updateSlot()
        present(plan ?: planBreak().also { plan = it })
    }

    private fun updateSlot() {
        val current = currentSlot()
        val same = current?.sameSongs(slot) ?: (slot == null)
        slot = current
        if (same) return
        plan = null
        retune()
    }

    private fun present(p: Plan) {
        endedWaiting = !p.ready
        if (endedWaiting) screen.changed()
        else if (!startTalk(p)) go(p)
    }

    /** After the song, play the station theme or a separate instrumental excerpt. */
    private fun startBed(t: Talk) {
        val theme = t.plan.theme
        val item = theme?.let { MediaItem.fromUri(Uri.fromFile(it.file)) } ?: exo.currentMediaItem ?: return
        val length = exo.duration.takeIf { it > 0 } ?: 0
        val offset = theme?.let { t.mix.stationOffset(it.ms) }
            ?: t.mix.bedStart(length, t.plan.music)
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
                        Log.e(LOG, "Radio instrumental unavailable, playing speech alone (fallback=true, song=${t.plan.song})", error)
                        stopBed()
                        screen.showOnAir(Shown(rules.name, "Instrumental unavailable. Voice only."))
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

    private fun segmentHistory() = prefs.getStringSet("radio_segments", emptySet()).orEmpty()

    private fun startTalk(p: Plan): Boolean {
        val next = p.next?.let { store.find(it) }
        val special = p.special?.takeIf { it.first.eligible(System.currentTimeMillis() / 1000, segmentHistory()) }
        val duet = p.sounds.singleOrNull()?.what == "duet"
        var sounds = if (special != null) listOf(special.second) + p.sounds.filter { it.what == "next" || it.what == "closing" }
        else if (!duet && p.forecast.isNotEmpty()) {
            val index = p.sounds.indexOfFirst { it.what == "message" || it.what == "next" }
            p.sounds.toMutableList().apply { addAll(if (index < 0) size else index, p.forecast) }
        } else p.sounds
        if (special == null && !duet && p.checkingWeather) {
            Log.w(LOG, "Weather delayed, presenter continues without it (fallback=true)")
            tell("Weather delayed. Skipping the forecast.")
        }
        val clockIndex = sounds.indexOfFirst { it.what == "time" }
        if (clockIndex >= 0) {
            val delay = RadioMix(rules, sounds.map { it.what to it.ms }).startMs(clockIndex)
            val current = p.clock(System.currentTimeMillis() + delay)?.let(p.voices::get)
            sounds = sounds.toMutableList().apply {
                if (current != null) set(clockIndex, current)
                else {
                    removeAt(clockIndex)
                    Log.w(LOG, "Clock changed after preload, skipping time (fallback=true)")
                    tell("Time announcement skipped after the clock changed.")
                }
            }
        }
        if (sounds.isEmpty() || next == null) return false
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
        val mix = RadioMix(rules, sounds.map { it.what to it.ms })
        val sources = mix.parts.map { part ->
            if (part.sound == null) silence(part.ms)
            else files.createMediaSource(MediaItem.fromUri(Uri.fromFile(sounds[part.sound].file)))
        }
        val t = Talk(p, mix)
        talking = t
        if (special == null) greeted = p.part
        sounds.firstOrNull { it.what == "story" || it.what == "occasion" || it.what == "dialogue" || it.what == "duet" }?.let { heard.add(it.file.name) }
        main.removeCallbacks(clearNotice)
        val label = when (special?.first?.what) {
            "news" -> "خبرهای جورجیا"
            "listener" -> "صدای شنونده"
            else -> rules.name
        }
        screen.showOnAir(Shown("● $label", "Next: " + listOf(next.title, next.artist).filter { it.isNotBlank() }.joinToString(" · ")))
        screen.changed()
        v.setMediaSources(sources)
        v.prepare()
        if (!mix.premixed) startBed(t)
        v.play()
        if (special != null) {
            val keys = p.segments.map { it.key }.toSet()
            prefs.edit().putStringSet("radio_segments", (segmentHistory() + special.first.key).intersect(keys)).apply()
        }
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
    private fun planBreak(remainingMs: Long = 0): Plan {
        val breakAt = System.currentTimeMillis() + remainingMs
        // The phone or the car may have synced a new catalog during this song.
        schedule = store.radioSchedule()
        updateSlot()
        val song = exo.currentMediaItem?.mediaId.orEmpty()
        val next = if (exo.hasNextMediaItem()) exo.getMediaItemAt(exo.nextMediaItemIndex).mediaId else null
        val p = Plan(breaks, song, next, slot?.part)
        val newSlot = p.part != greeted
        val alreadyHeard = heard.toSet()
        val playedOpening = opened
        val rules = rules
        val site = store.site
        if (next == null || io.isShutdown) { p.ready = true; return p }
        // Use the same per-stem cache keys as the song player. Neither a large next song
        // nor a slow weather request may hold the presenter's audio queue.
        download = ahead.submit {
            val upcoming = store.find(next) ?: return@submit
            try {
                CarCache.preload(context, site, upcoming)
            } catch (e: Exception) {
                if (Thread.currentThread().isInterrupted) return@submit
                Log.w(LOG, "Next song will stream at playback (fallback=true, song=$next)", e)
                main.post { if (plan === p) tell("Could not preload the next song. Streaming at playback.") }
            }
        }
        p.checkingWeather = RadioPlan.weatherDue(p.n, rules)
        val checkWeather = p.checkingWeather
        io.execute {
            val sounds = try {
                val radio = manifestNow()
                if (!radio.on) throw CarError("the radio is off on the web player")
                val info = radio.songs[song]
                p.music = info?.music
                if (info?.musicError == true) main.post {
                    if (plan === p) tell("Music levels unavailable. Using the song length.")
                }
                if (checkWeather && !forecast.isShutdown) forecast.execute {
                    try {
                        val report = weather(site)
                        val clips = RadioPlan.weatherClips(radio, song, report).map {
                            val file = clip(site, it.clip)
                            Sound(it.what, file, length(file))
                        }
                        main.post {
                            if (plan === p && talking == null) {
                                p.checkingWeather = false
                                p.forecast = clips
                            }
                        }
                    } catch (e: Exception) {
                        Log.w(LOG, "Radio omits unavailable weather (fallback=true)", e)
                        main.post {
                            p.checkingWeather = false
                            if (plan === p) tell("Weather unavailable. Skipping the forecast.")
                        }
                    }
                }
                val now = Calendar.getInstance(ULocale("fa_IR@calendar=persian"))
                now.timeInMillis = breakAt
                val said = RadioPlan.clips(p.n, song, next, radio, rules,
                    now.get(Calendar.HOUR_OF_DAY), now.get(Calendar.MINUTE),
                    heard = alreadyHeard, opened = playedOpening, occasion = iranianOccasion(now),
                    part = p.part, newSlot = newSlot, month = gregorianMonth(breakAt))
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
                p.segments = radio.segments
                radio.dueSegment(p.n, System.currentTimeMillis() / 1000, segmentHistory(), rules.preloadMs / 1000)?.let { segment ->
                    try {
                        val file = clip(site, segment.clip)
                        p.special = segment to Sound(segment.what, file, length(file).also { require(it > 0) })
                    } catch (e: Exception) {
                        Log.e(LOG, "Segment unavailable, using normal presenter (fallback=true)", e)
                        main.post { if (plan === p) tell("Radio segment unavailable. Regular presenter break.") }
                    }
                }
                // A missing clip must not silence every available sentence.
                // Use the filtered timeline for clock replacement too.
                val loaded = said.mapNotNull { part ->
                    try {
                        val file = clip(site, part.clip)
                        Sound(part.what, file, length(file).also { require(it > 0) })
                    } catch (e: Exception) {
                        Log.e(LOG, "Radio clip unavailable (part=${part.what}, fallback=true)", e)
                        main.post {
                            if (plan === p) tell("Part of the radio break is unavailable. Check the phone connection.")
                        }
                        null
                    }
                }
                val index = loaded.indexOfFirst { it.what == "time" }
                if (index >= 0) {
                    p.times = (radio.langs[info?.lang] ?: radio.langs.values.first()).time
                    p.voices[loaded[index].file.name] = loaded[index]
                    val at = breakAt + RadioMix(rules, loaded.map { it.what to it.ms }).startMs(index)
                    for (t in listOf(at, at - 60_000L, at + 60_000L)) {
                        val name = p.clock(t) ?: continue
                        if (name in p.voices) continue
                        try {
                            val file = clip(site, name)
                            p.voices[name] = Sound("time", file, length(file))
                        } catch (e: Exception) {
                            Log.w(LOG, "Clock preload failed, may skip time (fallback=true)", e)
                            main.post { if (plan === p) tell("Clock audio unavailable. May skip the time.") }
                        }
                    }
                }
                loaded
            } catch (e: Exception) {
                Log.w(LOG, "fallback: the radio goes on without its presenter (song=$song, fallback=true): ${e.message}")
                main.post { if (plan === p) tell("No presenter now: ${(e as? CarError)?.message ?: "the web player can't be reached"}.") }
                emptyList()
            }
            main.post {
                if (plan !== p) return@post // a skipped song's download finished late
                p.sounds = sounds
                p.ready = true
                if (endedWaiting) present(p)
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
        return RadioWeather(o.getString("sky"), o.getDouble("temp").roundToInt(), o.optString("unit"))
    }

    companion object {
        // Birthday dedications use Gregorian months even when the holiday calendar is Persian.
        private fun gregorianMonth(at: Long) = android.icu.util.GregorianCalendar().apply {
            timeInMillis = at
        }.get(Calendar.MONTH) + 1

        /** Local Solar Hijri date, matching static/radio.js. Suri is the eve of
         * the last Wednesday in Esfand, including years when Nowruz is a Wednesday. */
        internal fun iranianOccasion(date: Calendar): String? {
            val month = date.get(Calendar.MONTH) + 1
            val day = date.get(Calendar.DAY_OF_MONTH)
            return when {
                month == 9 && day == 30 -> "yalda"
                month == 1 && day == 1 -> "nowruz"
                month == 1 && day == 13 -> "sizdah"
                month == 12 && date.get(Calendar.DAY_OF_WEEK) == Calendar.TUESDAY &&
                    date.getActualMaximum(Calendar.DAY_OF_MONTH) - day in 1..7 -> "suri"
                else -> null
            }
        }

        const val OPENING_ID = "radio-opening"
        private const val LOG = "KaraokeCar"
        private const val PREF_BREAKS = "radio_breaks"
        private val CLIP = Regex("[0-9a-f]{16}[.]mp3")
    }
}
