package com.karaoke.tv.car

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.Typeface
import android.os.Handler
import android.os.Looper
import android.text.Layout
import android.text.StaticLayout
import android.text.TextDirectionHeuristics
import android.text.TextPaint
import android.text.TextUtils
import android.util.Log
import androidx.media3.common.ForwardingSimpleBasePlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import java.io.ByteArrayOutputStream
import java.util.concurrent.Executors
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import org.json.JSONObject

/** The lyrics as a picture: the song's name, the line being sung, and the next one. */
@OptIn(UnstableApi::class)
class LyricCard(private val px: Int) {
    private fun paint(size: Float, color: Int, bold: Boolean = false) = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = size
        this.color = color
        typeface = Typeface.create("sans-serif", if (bold) Typeface.BOLD else Typeface.NORMAL)
    }

    private fun layout(text: String, p: TextPaint, lines: Int): StaticLayout =
        StaticLayout.Builder.obtain(text, 0, text.length, p, (px * 0.88f).toInt())
            .setAlignment(Layout.Alignment.ALIGN_CENTER)
            .setTextDirection(TextDirectionHeuristics.FIRSTSTRONG_LTR) // Persian reads right to left
            .setMaxLines(lines).setEllipsize(TextUtils.TruncateAt.END)
            .setLineSpacing(0f, 1.1f).build()

    fun draw(song: String, now: String?, next: String?): ByteArray {
        val bmp = Bitmap.createBitmap(px, px, Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        c.drawRect(0f, 0f, px.toFloat(), px.toFloat(), Paint().apply {
            shader = LinearGradient(0f, 0f, px.toFloat(), px.toFloat(), Color.rgb(0x1e, 0x14, 0x42), Color.rgb(0x07, 0x06, 0x0c), Shader.TileMode.CLAMP)
        })
        val head = layout(song, paint(px * 0.045f, Color.argb(0x9e, 0xf6, 0xf4, 0xfb)), 1)
        val big = layout(now ?: "♪", paint(px * if (now == null) 0.16f else 0.085f, if (now == null) Color.rgb(0xff, 0xd5, 0x4a) else Color.WHITE, bold = true), 4)
        val small = next?.let { layout(it, paint(px * 0.055f, Color.argb(0x9e, 0xf6, 0xf4, 0xfb)), 2) }
        fun put(l: StaticLayout, y: Float) { c.save(); c.translate(px * 0.06f, y); l.draw(c); c.restore() }
        put(head, px * 0.06f)
        val gap = px * 0.05f
        val body = big.height + (small?.let { gap + it.height } ?: 0f)
        val top = maxOf(px * 0.16f, (px - body) / 2f)
        put(big, top)
        small?.let { put(it, top + big.height + gap) }
        return ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.JPEG, 85, it); bmp.recycle() }.toByteArray()
    }
}

/**
 * The car's player as Android Auto sees it: while a song plays, its title is the line being
 * sung (the largest text on the car's screen), the song's name goes under it, and its picture is
 * a card with that line and the next one. Android Auto draws a media app's screen itself, so
 * this is how lyrics reach it.
 */
@OptIn(UnstableApi::class)
class LyricsPlayer(private val exo: ExoPlayer, private val songOf: (String) -> JSONObject?,
                   private val rules: () -> LyricRules, private val card: LyricCard,
                   private val everyMs: Long) : ForwardingSimpleBasePlayer(exo) {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor() // the lyrics may come from the website
    private val renderer = Executors.newSingleThreadExecutor() // draw JPEG cards off the main thread
    private var lyricsFor: String? = null
    private var lyrics: Lyrics? = null
    private var loading = false
    private var skipIntro = false // the song just started: start it near the singing once the lyrics are here
    private var requested: Shown? = null
    private var shown: Shown? = null
    private var art: ByteArray? = null
    private var renderGen = 0L
    private var onAir: Shown? = null // the radio's presenter speaks: shown instead of the lyrics
    private var browsing: String? = null
    private val returnToLyrics = Runnable { leaveList() }

    /** Changing the current title and cover for each line can reset Android Auto's scroll.
     * Keep timing the lyrics, but expose the stable song metadata while the list opens.
     * Framework browsers don't always report leaving a list, so bound the hold. */
    fun openList(parent: String, holdMs: Long) {
        if (!exo.isPlaying || onAir != null || holdMs <= 0) return
        main.removeCallbacks(returnToLyrics)
        browsing = parent
        main.postDelayed(returnToLyrics, holdMs)
        invalidateState()
    }

    fun leaveList(parent: String? = browsing) {
        if (parent == null || parent != browsing) return
        main.removeCallbacks(returnToLyrics)
        browsing = null
        invalidateState()
    }

    /** The radio (CarRadio): while its presenter speaks after a song has ended, the car shows
     *  it playing, and Pause and Play are for the presenter. */
    interface Radio {
        fun sounding(): Boolean
        /** Play or Pause pressed; true if the radio took it. */
        fun setPlay(play: Boolean): Boolean
    }
    var radio: Radio? = null
    private val tick = object : Runnable {
        override fun run() {
            update()
            if (exo.isPlaying) main.postDelayed(this, everyMs)
        }
    }

    init {
        exo.addListener(object : Player.Listener {
            override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                leaveList()
                skipIntro = reason != Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT &&
                    (reason != Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED || exo.currentPosition == 0L)
                update()
                skipTheIntro()
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (!isPlaying) leaveList()
                main.removeCallbacks(tick)
                update()
                if (isPlaying) main.postDelayed(tick, everyMs)
            }

            override fun onPositionDiscontinuity(
                oldPosition: Player.PositionInfo, newPosition: Player.PositionInfo, reason: Int,
            ) {
                // Don't override a listener's seek while the lyrics are still downloading.
                if (reason == Player.DISCONTINUITY_REASON_SEEK &&
                    oldPosition.mediaItemIndex == newPosition.mediaItemIndex) skipIntro = false
                update()
            }
        })
        update()
        if (exo.isPlaying) main.postDelayed(tick, everyMs)
    }

    fun stopLyrics() {
        main.removeCallbacks(tick)
        main.removeCallbacks(returnToLyrics)
        io.shutdown()
        renderer.shutdown()
    }

    /** Shows [shown] instead of the lyrics (the radio's presenter speaks), or the lyrics again. */
    fun showOnAir(shown: Shown?) {
        if (shown == onAir) return
        onAir = shown
        requested = null
        update()
    }

    /** The radio changed what the car should show (playing or not). */
    fun changed() = invalidateState()

    override fun handleSetPlayWhenReady(playWhenReady: Boolean): ListenableFuture<*> {
        if (radio?.setPlay(playWhenReady) == true) { invalidateState(); return Futures.immediateVoidFuture() }
        return super.handleSetPlayWhenReady(playWhenReady)
    }

    /** As on the other screens: start a little before the singing (Skip the intro). */
    private fun skipTheIntro() {
        val l = lyrics ?: return
        if (!skipIntro) return
        skipIntro = false
        val start = l.startMs()
        if (start > exo.currentPosition) exo.seekTo(start)
    }

    private fun load(id: String?) {
        lyricsFor = id
        lyrics = null
        loading = id != null
        if (id == null || io.isShutdown) { loading = false; return }
        val currentRules = rules()
        io.execute {
            val got = try {
                songOf(id)?.let { Lyrics.of(it, currentRules) }
            } catch (e: Exception) {
                // Shown: the car shows the song's name and "♪" instead of the words.
                Log.w(LOG, "fallback: the song plays without lyrics, they can't be read (song=$id, fallback=true)", e)
                null
            }
            main.post {
                if (lyricsFor != id) return@post
                lyrics = got
                loading = false
                requested = null
                shown = null
                update()
                skipTheIntro()
            }
        }
    }

    private fun update() {
        val id = exo.currentMediaItem?.mediaId
        if (id == null) {
            if (lyricsFor != null || shown != null || art != null) {
                lyricsFor = null; lyrics = null; loading = false; requested = null; shown = null; art = null
                renderGen++
            }
            return
        }
        if (id != lyricsFor) {
            requested = null
            load(id)
        }
        val now = onAir ?: lyrics?.at(exo.currentPosition / 1000.0) ?: Shown(null, null)
        if (now == requested && (art != null || renderGen > 0L)) return
        requested = now
        val meta = exo.currentMediaItem?.mediaMetadata
        val header = listOfNotNull(meta?.title, meta?.artist).joinToString(" · ")
        val next = now.next ?: if (lyrics == null && !loading) "No lyrics for this song" else null
        val gen = ++renderGen
        if (renderer.isShutdown) return
        renderer.execute {
            val drawn = try {
                card.draw(header, now.now, next)
            } catch (e: Exception) {
                Log.w(LOG, "fallback: lyrics card could not be drawn (song=$id, fallback=true): ${e.message}")
                null
            }
            main.post {
                if (gen != renderGen) return@post
                shown = now
                if (drawn != null) art = drawn
                invalidateState()
            }
        }
    }

    override fun getState(): State {
        val s = super.getState().let {
            if (radio?.sounding() == true) it.buildUpon().setPlayWhenReady(true, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST).build() else it
        }
        if (browsing != null && onAir == null) return s
        val words = shown ?: return s
        val base = s.currentMetadata
        val m = base.buildUpon()
            .setTitle(words.now ?: base.title)
            .setArtist(if (words.now != null) listOfNotNull(base.title, base.artist).joinToString(" · ") else base.artist)
            .setArtworkData(art, MediaMetadata.PICTURE_TYPE_FRONT_COVER).setArtworkUri(null)
            .build()
        return s.buildUpon().setPlaylist(s.timeline, s.currentTracks, m).build()
    }

    private companion object { const val LOG = "KaraokeCar" }
}
