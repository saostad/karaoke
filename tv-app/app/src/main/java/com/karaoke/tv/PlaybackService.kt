package com.karaoke.tv

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.util.Log

/**
 * The phone app as a music player: while a song plays in the page (MainActivity's WebView), this
 * foreground service keeps the app running with the screen off or another app in front, and its
 * notification and the lock screen show the song with ⏮ ❚❚/▶ ⏭ (also the headphones' buttons).
 * The buttons go to the page (MainActivity.pageMedia → window.karaokeMedia in app.js).
 *
 * Paused, or between two songs (autoplay), it stays for [PAUSED_KEEP_MS], so ▶ on the lock screen
 * and the next song still work; then it goes, and so does its notification.
 */
class PlaybackService : Service() {
    data class NowPlaying(val playing: Boolean, val title: String, val artist: String,
                          val durationMs: Long, val positionMs: Long)

    companion object {
        private const val LOG = "KaraokePlayback"
        private const val CHANNEL = "playing"
        private const val NOTIFICATION = 7
        private const val PAUSED_KEEP_MS = 10 * 60 * 1000L
        private const val ACT = "com.karaoke.tv.playback."

        /** The page's media buttons: play, pause, nexttrack, previoustrack, seekto:<ms>. */
        var pageMedia: ((String) -> Unit)? = null

        private var running: PlaybackService? = null
        private var now: NowPlaying? = null

        /** A song plays (or stopped) in the page. Starts the service when a song starts. */
        fun update(context: Context, state: NowPlaying) {
            now = state
            val service = running
            if (service != null) { service.show(); return }
            if (!state.playing) return
            try {
                val start = Intent(context, PlaybackService::class.java)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) context.startForegroundService(start)
                else context.startService(start)
            } catch (e: Exception) { // Android 12+: not from the background (the song goes on anyway while it can)
                Log.w(LOG, "could not start the playback service", e)
            }
        }

        /** The page left the song (not for the next one): no notification any more. */
        fun stop() {
            now = null
            running?.finish()
        }

        /** Whether a song plays, or did a moment ago: the app must not pause its page. */
        val active get() = running != null || now?.playing == true
    }

    private val main = Handler(Looper.getMainLooper())
    private val finishLater = Runnable { finish() }
    private lateinit var session: MediaSession
    private var foreground = false

    private val audio by lazy { getSystemService(AudioManager::class.java) }
    private val gate = PlaybackFocus()
    private var requested = false
    private val change = AudioManager.OnAudioFocusChangeListener { event ->
        if (!requested) return@OnAudioFocusChangeListener
        when (event) {
            AudioManager.AUDIOFOCUS_LOSS -> {
                releaseFocus()
                pageMedia?.invoke("pause")
            }
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT ->
                gate.focus(false, now?.playing == true)?.let { pageMedia?.invoke(it) }
            AudioManager.AUDIOFOCUS_GAIN -> {
                // GAIN can precede the mode callback when a headset changes route.
                modeChanged(audio.mode)
                gate.focus(true, now?.playing == true)?.let { pageMedia?.invoke(it) }
            }
        }
    }
    private val request by lazy {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                .setAcceptsDelayedFocusGain(true)
                .setOnAudioFocusChangeListener(change, main).build()
        } else null
    }

    // Keep API 31 listener types out of class initialization on older phones.
    private var unregisterMode: (() -> Unit)? = null

    private fun modeChanged(mode: Int) {
        val inCall = mode == AudioManager.MODE_IN_CALL || mode == AudioManager.MODE_IN_COMMUNICATION ||
            mode == AudioManager.MODE_RINGTONE || mode == AudioManager.MODE_CALL_SCREENING
        gate.mode(inCall, now?.playing == true)?.let { pageMedia?.invoke(it) }
    }

    @Suppress("DEPRECATION")
    private fun syncFocus(playing: Boolean) {
        if (!playing) {
            if (!gate.pending) releaseFocus()
            return
        }
        if (!requested) {
            val result = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) audio.requestAudioFocus(request!!)
                else audio.requestAudioFocus(change, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN)
            if (result == AudioManager.AUDIOFOCUS_REQUEST_FAILED) {
                Log.e(LOG, "Media focus denied while starting phone playback")
                pageMedia?.invoke("pause")
                android.widget.Toast.makeText(this, R.string.audio_focus_denied, android.widget.Toast.LENGTH_SHORT).show()
                return
            }
            requested = true
            gate.focus(result == AudioManager.AUDIOFOCUS_REQUEST_GRANTED, true)?.let { pageMedia?.invoke(it) }
        }
        modeChanged(audio.mode)
    }

    @Suppress("DEPRECATION")
    private fun releaseFocus() {
        gate.cancel()
        if (!requested) return
        requested = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) audio.abandonAudioFocusRequest(request!!)
        else audio.abandonAudioFocus(change)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        running = this
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val listener = AudioManager.OnModeChangedListener { if (requested) modeChanged(it) }
            audio.addOnModeChangedListener(mainExecutor, listener)
            unregisterMode = { audio.removeOnModeChangedListener(listener) }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CHANNEL, getString(R.string.playing_channel), NotificationManager.IMPORTANCE_LOW)
                    .apply { setShowBadge(false) })
        }
        session = MediaSession(this, "Karaoke").apply {
            setCallback(object : MediaSession.Callback() {
                override fun onPlay() = page("play")
                // "Play …" by voice: Android Auto's songs have their own service (car/CarService);
                // here it goes on with the song in the page.
                override fun onPlayFromSearch(query: String?, extras: Bundle?) = page("play")
                override fun onPause() = page("pause")
                override fun onStop() = page("pause")
                override fun onSkipToNext() = page("nexttrack")
                override fun onSkipToPrevious() = page("previoustrack")
                override fun onSeekTo(pos: Long) = page("seekto:$pos")
            })
            setSessionActivity(openApp())
            isActive = true
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACT + "play" -> page("play")
            ACT + "pause" -> page("pause")
            ACT + "next" -> page("nexttrack")
            ACT + "previous" -> page("previoustrack")
        }
        show()
        return START_NOT_STICKY // the song lives in the page: without it, nothing to play
    }

    override fun onDestroy() {
        main.removeCallbacks(finishLater)
        unregisterMode?.invoke()
        releaseFocus()
        session.isActive = false
        session.release()
        if (running === this) running = null
        super.onDestroy()
    }

    private fun page(act: String) {
        if (act == "pause" || act == "nexttrack" || act == "previoustrack") releaseFocus()
        val to = pageMedia
        if (to != null) to(act) else startActivity(Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) // the app was closed: open it
    }

    private fun finish() {
        releaseFocus()
        main.removeCallbacks(finishLater)
        if (foreground) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            foreground = false
        }
        stopSelf()
    }

    /** The notification and the lock screen show [now]. */
    private fun show() {
        val state = now
        if (state == null) { finish(); return }
        main.removeCallbacks(finishLater)
        if (!state.playing) main.postDelayed(finishLater, PAUSED_KEEP_MS)
        session.setMetadata(MediaMetadata.Builder()
            .putString(MediaMetadata.METADATA_KEY_TITLE, state.title)
            .putString(MediaMetadata.METADATA_KEY_ARTIST, state.artist.ifEmpty { getString(R.string.app_name) })
            .putLong(MediaMetadata.METADATA_KEY_DURATION, state.durationMs)
            .build())
        session.setPlaybackState(PlaybackState.Builder()
            .setActions(PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE or
                PlaybackState.ACTION_SKIP_TO_NEXT or PlaybackState.ACTION_SKIP_TO_PREVIOUS or
                PlaybackState.ACTION_SEEK_TO or PlaybackState.ACTION_STOP)
            .setState(if (state.playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED,
                state.positionMs, if (state.playing) 1f else 0f, SystemClock.elapsedRealtime())
            .build())
        val notification = notification(state)
        if (!foreground) {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
                } else startForeground(NOTIFICATION, notification)
                foreground = true
            } catch (e: Exception) { // from the background, without a tap on the notification
                Log.w(LOG, "could not show the song in a notification", e)
                stopSelf()
            }
        } else getSystemService(NotificationManager::class.java).notify(NOTIFICATION, notification)
        // Android 15+ requires the foreground service to be running before requesting focus.
        if (foreground) syncFocus(state.playing)
    }

    private fun notification(state: NowPlaying): Notification {
        val b = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) Notification.Builder(this, CHANNEL)
        else @Suppress("DEPRECATION") Notification.Builder(this)
        val toggle = if (state.playing) button(R.drawable.ic_media_pause, R.string.media_pause, "pause")
        else button(R.drawable.ic_media_play, R.string.media_play, "play")
        return b.setSmallIcon(R.drawable.ic_music_note)
            .setContentTitle(state.title)
            .setContentText(state.artist.ifEmpty { getString(R.string.app_name) })
            .setContentIntent(openApp())
            .setVisibility(Notification.VISIBILITY_PUBLIC) // on the lock screen too
            .setOngoing(state.playing)
            .setShowWhen(false)
            .addAction(button(R.drawable.ic_media_previous, R.string.media_previous, "previous"))
            .addAction(toggle)
            .addAction(button(R.drawable.ic_media_next, R.string.media_next, "next"))
            .setStyle(Notification.MediaStyle().setMediaSession(session.sessionToken).setShowActionsInCompactView(0, 1, 2))
            .build()
    }

    private fun button(icon: Int, label: Int, act: String): Notification.Action {
        val intent = PendingIntent.getService(this, act.hashCode(),
            Intent(this, PlaybackService::class.java).setAction(ACT + act),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        return Notification.Action.Builder(Icon.createWithResource(this, icon), getString(label), intent).build()
    }

    private fun openApp(): PendingIntent = PendingIntent.getActivity(this, 0,
        Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
}
