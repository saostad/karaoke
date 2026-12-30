package com.karaoke.tv.car

import android.content.Context
import android.os.Handler
import android.os.Looper
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.TrackGroup
import androidx.media3.common.Tracks
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.RendererCapabilities
import androidx.media3.exoplayer.RendererConfiguration
import androidx.media3.exoplayer.RenderersFactory
import androidx.media3.exoplayer.audio.AudioRendererEventListener
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.DefaultAudioSink
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import androidx.media3.exoplayer.audio.MediaCodecAudioRenderer
import androidx.media3.exoplayer.drm.DrmSessionManagerProvider
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector
import androidx.media3.exoplayer.source.ForwardingTimeline
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.source.TrackGroupArray
import androidx.media3.exoplayer.source.WrappingMediaSource
import androidx.media3.exoplayer.trackselection.ExoTrackSelection
import androidx.media3.exoplayer.trackselection.FixedTrackSelection
import androidx.media3.exoplayer.trackselection.TrackSelector
import androidx.media3.exoplayer.trackselection.TrackSelectorResult
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy

/*
 * The music and the singer's voice, played together as one song, as the other screens do
 * (static/app.js StemPlayer): one player reads both files (a MergingMediaSource) and gives
 * each to its own audio renderer. The music's renderer keeps the time; the voice's follows it,
 * at the singer's level. Pause, seek and the next song move both at once.
 */

/** The voice's sound: the player's volume (and ducking) times the singer's level. */
@OptIn(UnstableApi::class)
class SingerSink(sink: AudioSink, @Volatile var level: Float) : ForwardingAudioSink(sink) {
    private var volume = 1f

    override fun setVolume(volume: Float) {
        this.volume = volume
        super.setVolume(volume * level)
    }

    /** Use the current level (call on the playback thread: [Stems.setSinger]). */
    fun apply() = super.setVolume(volume * level)
}

/** Plays the voice; the music's renderer is the clock (a player has only one). */
@OptIn(UnstableApi::class)
private class VoiceRenderer(context: Context, handler: Handler, listener: AudioRendererEventListener, sink: AudioSink) :
    MediaCodecAudioRenderer(context, MediaCodecSelector.DEFAULT, handler, listener, sink) {
    override fun getMediaClock() = null
    override fun getName() = "VoiceRenderer"
}

/** Resolve the cue during Media3's preparation of this song, including when it buffers
 * ahead during the opening. Both stems start there. Unlike clipping the files, a window
 * default keeps lyric/fade times, saved positions and explicit seeks on the original clock. */
@OptIn(UnstableApi::class)
private class SongSource(source: MediaSource, private val cue: (String, (Long) -> Unit) -> Unit) :
    WrappingMediaSource(source) {
    private var preparation: Handler? = null
    private var startUs = 0L

    override fun prepareSourceInternal() {
        val playback = Handler(Looper.myLooper()!!)
        preparation = playback
        cue(mediaItem.mediaId) { ms ->
            playback.post {
                if (preparation !== playback) return@post
                startUs = ms * 1000
                prepareChildSource()
            }
        }
    }

    override fun onChildSourceInfoRefreshed(newTimeline: Timeline) {
        val cueUs = startUs
        if (cueUs == 0L) return refreshSourceInfo(newTimeline)
        refreshSourceInfo(object : ForwardingTimeline(newTimeline) {
            override fun getWindow(index: Int, window: Timeline.Window, projectionUs: Long): Timeline.Window {
                super.getWindow(index, window, projectionUs)
                window.defaultPositionUs = cueUs
                return window
            }
        })
    }

    override fun releaseSourceInternal() {
        preparation = null
        super.releaseSourceInternal()
    }
}

/**
 * The music (from the song's media item) and its voice next to it: files on the phone are read
 * as they are; songs on the website stream through [streamed] (the cache, [CarCache]).
 */
@OptIn(UnstableApi::class)
private class StemsSource(context: Context, private val voiceOf: (MediaItem) -> MediaItem?,
                          streamed: DataSource.Factory, private val cue: (String, (Long) -> Unit) -> Unit) : MediaSource.Factory {
    private val files = ProgressiveMediaSource.Factory(DefaultDataSource.Factory(context))
    private val web = ProgressiveMediaSource.Factory(streamed)

    private fun source(item: MediaItem): MediaSource {
        val scheme = item.localConfiguration?.uri?.scheme
        return (if (scheme == "http" || scheme == "https") web else files).createMediaSource(item)
    }

    override fun createMediaSource(mediaItem: MediaItem): MediaSource {
        val music = source(mediaItem)
        if (mediaItem.mediaId == CarRadio.OPENING_ID) return music
        val voice = voiceOf(mediaItem)
        return SongSource(if (voice == null) music else MergingMediaSource(music, source(voice)), cue)
    }

    override fun setDrmSessionManagerProvider(provider: DrmSessionManagerProvider) = apply {
        files.setDrmSessionManagerProvider(provider); web.setDrmSessionManagerProvider(provider)
    }
    override fun setLoadErrorHandlingPolicy(policy: LoadErrorHandlingPolicy) = apply {
        files.setLoadErrorHandlingPolicy(policy); web.setLoadErrorHandlingPolicy(policy)
    }
    override fun getSupportedTypes(): IntArray = files.supportedTypes
}

/** Music to the first audio renderer, voice to the second; nothing else is played. */
@OptIn(UnstableApi::class)
private class StemsTracks : TrackSelector() {
    override fun selectTracks(
        rendererCapabilities: Array<RendererCapabilities>, trackGroups: TrackGroupArray,
        periodId: MediaSource.MediaPeriodId, timeline: Timeline,
    ): TrackSelectorResult {
        val audio = (0 until trackGroups.length).map { trackGroups[it] }.filter { it.type == C.TRACK_TYPE_AUDIO }
        // A merged song's groups are "0:…" (music) and "1:…" (voice); a song alone has one.
        fun group(i: Int): TrackGroup? = audio.firstOrNull { it.id.startsWith("$i:") } ?: audio.getOrNull(i)
        val configs = arrayOfNulls<RendererConfiguration>(rendererCapabilities.size)
        val selections = arrayOfNulls<ExoTrackSelection>(rendererCapabilities.size)
        val groups = mutableListOf<Tracks.Group>()
        var audioRenderer = 0
        for ((r, caps) in rendererCapabilities.withIndex()) {
            if (caps.trackType != C.TRACK_TYPE_AUDIO) continue
            val g = group(audioRenderer++) ?: continue
            configs[r] = RendererConfiguration.DEFAULT
            selections[r] = FixedTrackSelection(g, 0)
            groups += Tracks.Group(g, false, intArrayOf(C.FORMAT_HANDLED), booleanArrayOf(true))
        }
        return TrackSelectorResult(configs, selections, Tracks(groups), null)
    }

    override fun onSelectionActivated(info: Any?) {}
}

/** A call can suppress playback without changing playWhenReady. Arm once per
 * interruption, and only if both renderers were already playing this window. */
internal class StemResume {
    private var started: Any? = null
    private var pending = false

    fun update(window: Any?, playing: Boolean, interrupted: Boolean, position: Long): Long? {
        if (window == null || window != started) {
            started = null
            pending = false
        }
        if (window == null) return null
        if (interrupted && started != null) pending = true
        if (!playing || interrupted) return null
        started = window
        val align = pending
        pending = false
        // Media3 skips a seek to the current millisecond. The preceding millisecond
        // forces both sinks to flush against one timestamp without skipping audio.
        return if (align && position > 0) position - 1 else null
    }
}

/** The player for the car: [player] plays a song's music and voice together. */
@OptIn(UnstableApi::class)
class Stems(context: Context, singer: Float, voiceOf: (MediaItem) -> MediaItem?, streamed: DataSource.Factory,
            cue: (String, (Long) -> Unit) -> Unit) {
    private val voiceSink = SingerSink(DefaultAudioSink.Builder(context).build(), singer)

    val player: ExoPlayer = ExoPlayer.Builder(context, RenderersFactory { handler, _, audio, _, _ ->
        arrayOf<Renderer>(
            MediaCodecAudioRenderer(context, MediaCodecSelector.DEFAULT, handler, audio, DefaultAudioSink.Builder(context).build()),
            VoiceRenderer(context, handler, audio, voiceSink),
        )
    }).setMediaSourceFactory(StemsSource(context, voiceOf, streamed, cue))
        .setTrackSelector(StemsTracks())
        .setAudioAttributes(androidx.media3.common.AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(), true)
        .setHandleAudioBecomingNoisy(true) // headphones or the car unplugged: pause
        .build()

    init {
        player.addListener(object : Player.Listener {
            private val sync = StemResume()
            private val window = Timeline.Window()

            override fun onEvents(player: Player, events: Player.Events) {
                val active = player.playbackState == Player.STATE_READY || player.playbackState == Player.STATE_BUFFERING
                val merged = active &&
                    player.isCurrentMediaItemSeekable &&
                    player.currentTracks.groups.count { it.type == C.TRACK_TYPE_AUDIO && it.isSelected } == 2
                val uid = if (merged) player.currentTimeline.getWindow(player.currentMediaItemIndex, window).uid else null
                val interrupted = !player.playWhenReady ||
                    player.playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_TRANSIENT_AUDIO_FOCUS_LOSS
                sync.update(uid, player.isPlaying, interrupted, player.currentPosition)?.let { player.seekTo(it) }
            }
        })
    }

    val singer: Float get() = voiceSink.level

    /** The singer's level, 0 (karaoke) to 1 (as recorded). */
    fun setSinger(level: Float) {
        voiceSink.level = level.coerceIn(0f, 1f)
        player.createMessage { _, _ -> voiceSink.apply() }.send() // on the playback thread
    }
}
