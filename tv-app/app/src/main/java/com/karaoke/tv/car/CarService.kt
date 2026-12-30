package com.karaoke.tv.car

import android.content.ContentProvider
import android.content.ContentResolver
import android.content.ContentValues
import android.content.Context
import android.content.SharedPreferences
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.CommandButton
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaConstants
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionError
import androidx.media3.session.SessionResult
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import com.karaoke.tv.Discovery
import com.karaoke.tv.R
import java.io.FileNotFoundException
import java.util.concurrent.Executors

/**
 * Karaoke in Android Auto: every song on the web player, as the website shows them (kept up to
 * date while Android Auto is open), with the lyrics on the car's screen (LyricsPlayer) and Singer
 * louder / quieter buttons. Songs downloaded on the phone (Songs for the car) play from it;
 * the others stream and are kept as they play ([CarCache]), so none is fetched twice.
 * Shows a grid on Home and lists in Recents, Artists and Library, and remembers the last
 * played song so Android Auto's dashboard widget is ready when the car starts.
 */
@OptIn(UnstableApi::class)
class CarService : MediaLibraryService() {
    private lateinit var store: Store
    private lateinit var sync: Sync
    private lateinit var stems: Stems
    private lateinit var player: LyricsPlayer
    private lateinit var radio: CarRadio
    private var session: MediaLibrarySession? = null
    private val library by lazy { Library() }
    private var djMode = false
    private val prefs by lazy { getSharedPreferences("car", MODE_PRIVATE) }
    private val step by lazy { resources.getInteger(R.integer.car_singer_step) / 100f }
    private val djQueueSize by lazy { resources.getInteger(R.integer.car_dj_queue_size) }
    private val djTopK get() = radioSetting("dj_variety", R.integer.car_dj_top_k)
    private val djArtistGap get() = radioSetting("dj_artist_gap", R.integer.car_dj_artist_gap)

    private fun radioSetting(key: String, resource: Int): Int {
        val default = resources.getInteger(resource)
        return if (radio.on) store.playerSettings.optInt(key, default) else default
    }
    private val main = Handler(Looper.getMainLooper())
    private val asking = Executors.newSingleThreadExecutor() // the website's song list
    private var askedAt = 0L
    // Plays, for the Library's play counts on the computer (Plays.kt).
    private val counter by lazy { PlayCounter(resources.getInteger(R.integer.car_play_counts_after_seconds) * 1000L) }
    private val outbox by lazy {
        PlaysOutbox({ prefs.getString(PREF_PLAYS, null) }, { prefs.edit().putString(PREF_PLAYS, it).apply() })
    }
    private val playSender by lazy {
        HttpPlaySender(resources.getInteger(R.integer.car_connect_timeout_ms),
            resources.getInteger(R.integer.car_read_timeout_ms), "Karaoke-Android")
    }
    private var heardAt = 0L
    private val playTick = object : Runnable {
        override fun run() { if (heard()) main.postDelayed(this, 1000L) }
    }

    /** What played since the last look may make the song count. True while it plays. */
    private fun heard(): Boolean {
        val now = SystemClock.elapsedRealtime()
        val p = stems.player
        val song = p.currentMediaItem?.mediaId?.takeUnless { it == CarRadio.OPENING_ID }
        val counted = counter.tick(song, p.isPlaying, now - heardAt, p.duration)
        heardAt = now
        if (counted != null) {
            outbox.add(counted, System.currentTimeMillis())
            sendPlays()
        }
        return p.isPlaying
    }
    private val playlistListener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
        if (key == "playlists") notifyHome()
    }
    private var homeDay = Discovery.today()
    private val refreshTick = object : Runnable {
        override fun run() {
            if (homeDay != Discovery.today()) notifyHome()
            refresh(force = true)
            main.postDelayed(this, resources.getInteger(R.integer.car_refresh_seconds) * 1000L)
        }
    }

    override fun onCreate() {
        super.onCreate()
        store = carStore(this)
        sync = Sync(store, HttpWeb(resources.getInteger(R.integer.car_connect_timeout_ms),
            resources.getInteger(R.integer.car_read_timeout_ms), "Karaoke-Android"), CarCache.copier(this))
        val start = prefs.getInt("singer", resources.getInteger(R.integer.car_singer_start)) / 100f
        stems = Stems(this, start, ::voiceItem, CarCache.streaming(this)) { id, ready ->
            main.post { player.prepareStart(id, ready) }
        }
        stems.player.addListener(object : Player.Listener {
            override fun onPlayerError(error: PlaybackException) {
                Log.e(LOG, "a song for the car can't be played (song=${stems.player.currentMediaItem?.mediaId})", error)
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                if (mediaItem != null) savePlayback(mediaItem.mediaId, stems.player.currentPosition, recordHistory = true)
                counter.restart(mediaItem?.mediaId)
                if (djMode && mediaItem != null) topUpDjQueue()
            }

            override fun onPositionDiscontinuity(old: Player.PositionInfo, new: Player.PositionInfo, reason: Int) {
                if (reason == Player.DISCONTINUITY_REASON_SEEK && !stems.player.isPlaying)
                    savePlayback(new.mediaItem?.mediaId, new.positionMs, recordHistory = false)
            }

            override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) {
                if (shuffleModeEnabled && djMode) djMode = false
                session?.setMediaButtonPreferences(buttons())
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                main.removeCallbacks(playTick)
                if (isPlaying) {
                    heardAt = SystemClock.elapsedRealtime()
                    main.postDelayed(playTick, 1000L)
                } else heard() // what played up to now
                if (!isPlaying) {
                    savePlayback(stems.player.currentMediaItem?.mediaId,
                        stems.player.currentPosition.coerceAtLeast(0L), recordHistory = false)
                }
            }
        })
        player = LyricsPlayer(stems.player, { id -> store.find(id)?.let { CarCache.songJson(this, store.site, it) } },
            // The radio has its own choice of full or shortened song intros.
            { store.rules.let { if (::radio.isInitialized && radio.on) it.copy(skipIntro = radio.rules.skipIntro) else it } },
            LyricCard(resources.getInteger(R.integer.car_card_px)),
            resources.getInteger(R.integer.car_lyrics_check_ms).toLong())
        radio = CarRadio(this, stems.player, store, player, HttpWeb(resources.getInteger(R.integer.car_connect_timeout_ms),
            resources.getInteger(R.integer.car_read_timeout_ms), "Karaoke-Android"), ::requeueForDj) {
            session?.setMediaButtonPreferences(buttons())
        }
        player.radio = radio
        session = MediaLibrarySession.Builder(this, player, library)
            .setMediaButtonPreferences(buttons())
            // Android Auto interpolates the progress bar locally; periodic position ticks trigger
            // Android Auto's browse-screen scroll-reset bug while music is playing.
            .setPeriodicPositionUpdateEnabled(false)
            .build()
        prefs.registerOnSharedPreferenceChangeListener(playlistListener)
        main.post(refreshTick)
    }

    // ---------- the website's songs, kept up to date ----------
    /**
     * Ask the website whether its songs changed (a "not modified" answer when not); if they did,
     * the car's lists show the new ones, and the downloaded songs are brought up to date.
     */
    private fun refresh(force: Boolean = false) {
        val site = store.site
        if (force) sendPlays()
        if (site.isEmpty() || asking.isShutdown) return
        val now = SystemClock.elapsedRealtime()
        if (!force && now - askedAt < resources.getInteger(R.integer.car_refresh_min_seconds) * 1000L) return
        askedAt = now
        asking.execute {
            val previous = store.library()
            val station = stationName()
            val changed = try { sync.refresh(site) } catch (e: Exception) {
                Log.w(LOG, "fallback: the car shows the songs it last saw, the web player can't be asked (site=$site, fallback=true): ${e.message}")
                return@execute
            }
            // The phone may already have fetched the new order before this request.
            if (!changed) {
                main.post { library.refreshLayout() }
                return@execute
            }
            // News, greetings and radio rotation share the catalogue's ETag with the songs.
            // Keep those updates, but don't rebuild every page the driver has opened for them.
            if (previous != store.library() || station != stationName()) main.post { library.reload() }
            else main.post { library.refreshLayout() }
            val listed = store.listed().associateBy { it.id }
            carWork.execute {
                var updated = false
                for (k in store.songs()) {
                    val song = listed[k.id] ?: continue
                    try {
                        if (sync.keep(site, song)) updated = true
                    } catch (e: Exception) {
                        Log.w(LOG, "a downloaded song could not be brought up to date (song=${k.id}): ${e.message}")
                    }
                }
                if (updated) main.post { library.reload() }
            }
        }
    }

    /** The plays kept on the phone go to the website, if it can be reached now. */
    private fun sendPlays() {
        val site = store.site
        if (site.isEmpty() || asking.isShutdown) return
        asking.execute {
            val took = outbox.send(site, playSender)
            if (took > 0) Log.i(LOG, "plays sent to the web player for the play counts (plays=$took)")
        }
    }

    private fun categories(songs: List<Kept> = playableSongs()) =
        CarBrowse.categories(songs, recentIds(), prefs.getString("playlists", null), Discovery.today())

    private fun notifyHome() {
        homeDay = Discovery.today()
        library.reload { it == CarBrowse.TAB_HOME || it.startsWith(CarBrowse.CATEGORY) }
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo) = session

    override fun onTaskRemoved(rootIntent: android.content.Intent?) {
        if (!player.playWhenReady || player.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        prefs.unregisterOnSharedPreferenceChangeListener(playlistListener)
        main.removeCallbacks(refreshTick)
        main.removeCallbacks(playTick)
        heard() // a song played up to here may count
        asking.shutdown()
        savePlayback(stems.player.currentMediaItem?.mediaId,
            stems.player.currentPosition.coerceAtLeast(0L), recordHistory = false)
        radio.release()
        player.stopLyrics()
        session?.run { player.release(); release() }
        session = null
        super.onDestroy()
    }

    // ---------- playback history & resumption ----------
    private fun recentIds(): List<String> = CarBrowse.parseRecents(prefs.getString(PREF_RECENTS, null))

    private fun savePlayback(songId: String?, positionMs: Long, recordHistory: Boolean) {
        if (songId.isNullOrBlank() || songId == CarRadio.OPENING_ID) return
        val editor = prefs.edit()
            .putString(PREF_LAST_SONG, songId)
            .putLong(PREF_LAST_POS_MS, positionMs.coerceAtLeast(0L))
        if (radio.on) {
            editor.putString(PREF_RADIO_SONG, songId)
                .putLong(PREF_RADIO_POS_MS, positionMs.coerceAtLeast(0L))
        }
        if (!recordHistory) {
            editor.apply()
            return
        }
        val previous = recentIds()
        val updated = CarBrowse.recordRecent(previous, songId)
        if (updated != previous) {
            editor.putString(PREF_RECENTS, CarBrowse.serializeRecents(updated))
        }
        editor.apply()
        if (updated != previous) {
            // Keep Home in place as "Sing again" rotates. Only its first appearance adds a row.
            library.reload {
                it == CarBrowse.TAB_RECENTS || it == CarBrowse.RECENT_ROOT || it == CarBrowse.CATEGORY + "again" ||
                    (it == CarBrowse.TAB_HOME && previous.isEmpty())
            }
        }
    }

    // ---------- the singer's voice, DJ mode, and shuffle ----------
    private fun buttons(): ImmutableList<CommandButton> {
        val now = (stems.singer * 100).toInt()
        val shuffling = stems.player.shuffleModeEnabled
        return ImmutableList.of(
            // On the radio, this button turns it off (the songs go on as DJ Mix).
            CommandButton.Builder(when { radio.on -> CommandButton.ICON_SIGNAL; djMode -> CommandButton.ICON_SHUFFLE_STAR
                    else -> CommandButton.ICON_RADIO })
                .setSessionCommand(TOGGLE_DJ)
                .setDisplayName(when { radio.on -> "${radio.rules.name}: On"; djMode -> "DJ: On"; else -> "DJ: Off" }).build(),
            CommandButton.Builder(if (shuffling) CommandButton.ICON_SHUFFLE_ON else CommandButton.ICON_SHUFFLE_OFF)
                .setSessionCommand(TOGGLE_SHUFFLE)
                .setDisplayName(if (shuffling) "Shuffle: On" else "Shuffle: Off").build(),
            CommandButton.Builder(CommandButton.ICON_MINUS).setSessionCommand(QUIETER)
                .setDisplayName("Singer quieter ($now%)").build(),
            CommandButton.Builder(CommandButton.ICON_PLUS).setSessionCommand(LOUDER)
                .setDisplayName("Singer louder ($now%)").build(),
        )
    }

    private fun singer(by: Float) {
        stems.setSinger(Math.round((stems.singer + by) * 100) / 100f)
        // The radio keeps its own level (100% at first: the songs as recorded), as on the other screens.
        prefs.edit().putInt(if (radio.on) PREF_RADIO_SINGER else "singer", (stems.singer * 100).toInt()).apply()
        session?.setMediaButtonPreferences(buttons())
    }

    /** Dorna Radio: the songs of DJ Mix, with the presenter between them (CarRadio). */
    private fun radioOn(resuming: Boolean) {
        djMode = true
        stems.player.shuffleModeEnabled = false
        radio.start(resuming)
        stems.setSinger(prefs.getInt(PREF_RADIO_SINGER, radio.rules.singerVolume) / 100f)
        session?.setMediaButtonPreferences(buttons())
    }

    /** Anything else picked, or the radio's button pressed: the songs go on without the presenter. */
    private fun radioOff() {
        prefs.edit().remove(PREF_RADIO).apply()
        if (!radio.on) return
        savePlayback(stems.player.currentMediaItem?.mediaId, stems.player.currentPosition, recordHistory = false)
        radio.stop()
        stems.setSinger(prefs.getInt("singer", resources.getInteger(R.integer.car_singer_start)) / 100f)
        session?.setMediaButtonPreferences(buttons())
    }

    private fun toggleDj() {
        if (radio.on) { radioOff(); return }
        djMode = !djMode
        if (djMode) {
            stems.player.shuffleModeEnabled = false
            requeueForDj()
        }
        session?.setMediaButtonPreferences(buttons())
    }

    private fun toggleShuffle() {
        val next = !stems.player.shuffleModeEnabled
        if (next) { radioOff(); djMode = false }
        stems.player.shuffleModeEnabled = next
        if (next && stems.player.mediaItemCount <= 1) {
            val all = playableSongs()
            val curId = stems.player.currentMediaItem?.mediaId
            val rest = CarDj.shuffleQueue(all.filter { it.id != curId })
            if (rest.isNotEmpty()) stems.player.addMediaItems(rest.map { item(it) })
        }
        session?.setMediaButtonPreferences(buttons())
    }

    /** Seamlessly replace the upcoming queue after the currently playing song with mood-matched DJ tracks. */
    private fun requeueForDj() {
        val p = stems.player
        val curIdx = p.currentMediaItemIndex
        val curId = p.currentMediaItem?.mediaId ?: return
        val all = playableSongs()
        val seed = all.firstOrNull { it.id == curId } ?: return
        val pool = if (radio.on) radio.songs(all) else all
        val upcoming = CarDj.djQueue(seed, pool, recentIds(), count = djQueueSize,
            topK = djTopK, artistGap = djArtistGap, includeSeed = false, rotation = radio.rotation)
        if (curIdx + 1 < p.mediaItemCount) p.removeMediaItems(curIdx + 1, p.mediaItemCount)
        if (upcoming.isNotEmpty()) p.addMediaItems(upcoming.map { item(it) })
    }

    /** Keep DJ mode flowing endlessly by appending more mood-matched tracks near the end of the queue. */
    private fun topUpDjQueue() {
        val p = stems.player
        val remaining = p.mediaItemCount - 1 - p.currentMediaItemIndex
        if (remaining >= 5 || p.mediaItemCount == 0) return
        val lastId = p.getMediaItemAt(p.mediaItemCount - 1).mediaId
        val all = playableSongs().let { if (radio.on) radio.songs(it) else it }
        val seed = all.firstOrNull { it.id == lastId } ?: return
        val already = (maxOf(0, p.currentMediaItemIndex - 10) until p.mediaItemCount)
            .map { p.getMediaItemAt(it).mediaId }.toSet()
        val more = CarDj.djQueue(seed, all, recentIds(), count = djQueueSize,
            topK = djTopK, artistGap = djArtistGap, excludeIds = already, includeSeed = false, rotation = radio.rotation)
            .ifEmpty { CarDj.djQueue(seed, all, recentIds(), count = djQueueSize, topK = djTopK, artistGap = djArtistGap, includeSeed = false, rotation = radio.rotation) }
        if (more.isNotEmpty()) p.addMediaItems(more.map { item(it) })
    }

    private fun actionItem(
        id: String,
        title: String,
        subtitle: String?,
        glyph: String,
        groupTitle: String? = null,
        browsable: Boolean = false,
    ): MediaItem = MediaItem.Builder().setMediaId(id).setMediaMetadata(MediaMetadata.Builder()
        .setTitle(title)
        .setSubtitle(subtitle)
        .setArtworkUri(CarArt.cardUri(this, "action", id, title, glyph = glyph))
        .setIsPlayable(!browsable)
        .setIsBrowsable(browsable)
        .setMediaType(if (browsable) MediaMetadata.MEDIA_TYPE_FOLDER_MIXED else MediaMetadata.MEDIA_TYPE_MUSIC)
        .setExtras(if (browsable) listExtras(groupTitle) else Bundle().apply {
            if (groupTitle != null) putString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE, groupTitle)
        })
        .build()).build()

    private fun stationName(): String? = store.playerSettings.let {
        if (it.has("radio_name") && it.optBoolean("radio_on", true)) RadioRules.from(it).name else null
    }

    private fun preferRadio() = store.playerSettings.optBoolean("car_resume_radio") && stationName() != null

    /** The station has its own bookmark. Older installs only saved the last player item. */
    private fun radioBookmark(songs: List<Kept>): Pair<Kept, Long>? {
        val legacy = !prefs.contains(PREF_RADIO_SONG) && prefs.getBoolean(PREF_RADIO, false)
        val id = prefs.getString(if (legacy) PREF_LAST_SONG else PREF_RADIO_SONG, null) ?: return null
        val song = songs.firstOrNull { it.id == id } ?: return null
        val position = prefs.getLong(if (legacy) PREF_LAST_POS_MS else PREF_RADIO_POS_MS, 0L)
        val end = store.radioFade(id)?.endMs ?: (song.duration * 1000).toLong()
        // An announcement after the fade is not a partly heard song.
        if (end > 0L && position >= end) return null
        return song to position.coerceAtLeast(0L)
    }

    private fun radioItem(songs: List<Kept>, groupTitle: String? = null): MediaItem? {
        if (songs.isEmpty()) return null
        return stationName()?.let { actionItem(CarBrowse.ACTION_RADIO, it, null, "radio", groupTitle) }
    }

    private fun shortcut(id: String, songs: List<Kept>, group: String? = null): MediaItem? {
        if (songs.isEmpty()) return null
        return when (id) {
            CarBrowse.ACTION_RADIO -> radioItem(songs, group)
            CarBrowse.ACTION_DJ -> actionItem(id, "DJ Mix", "Matches current mood", "dj", group)
            CarBrowse.ACTION_SURPRISE -> actionItem(id, "Surprise me", "Random song mix", "surprise", group)
            CarBrowse.ACTION_SHUFFLE_ALL -> actionItem(id, "Shuffle all",
                if (songs.size == 1) "1 song" else "${songs.size} songs", "shuffle", group)
            CarBrowse.ACTION_SINGERS -> {
                val count = CarBrowse.artists(songs).size
                actionItem(id, "Pick a singer", if (count == 1) "1 singer" else "$count singers",
                    "singer", group, browsable = true)
            }
            else -> null
        }
    }

    // ---------- what the car lists ----------
    private fun gridExtras(): Bundle = Bundle().apply {
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
    }

    private fun listExtras(groupTitle: String? = null): Bundle = Bundle().apply {
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM)
        if (groupTitle != null) putString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE, groupTitle)
    }

    private fun rootParams(): LibraryParams = LibraryParams.Builder().setExtras(Bundle().apply {
        putBoolean(EXTRA_CONTENT_STYLE_SUPPORTED, true)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
        putBoolean(MediaConstants.EXTRAS_KEY_SLOT_RESERVATION_SEEK_TO_PREV, true)
        putBoolean(MediaConstants.EXTRAS_KEY_SLOT_RESERVATION_SEEK_TO_NEXT, true)
    }).build()

    private fun iconUri(resId: Int): Uri = Uri.Builder()
        .scheme(ContentResolver.SCHEME_ANDROID_RESOURCE)
        .authority(resources.getResourcePackageName(resId))
        .appendPath(resources.getResourceTypeName(resId))
        .appendPath(resources.getResourceEntryName(resId))
        .build()

    private fun tabItem(id: String, title: String, iconRes: Int, mediaType: Int, extras: Bundle = listExtras()): MediaItem =
        MediaItem.Builder().setMediaId(id).setMediaMetadata(MediaMetadata.Builder()
            .setTitle(title)
            .setArtworkUri(iconUri(iconRes))
            .setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(mediaType)
            .setExtras(extras)
            .build()).build()

    private fun tabs(): List<MediaItem> = listOf(
        tabItem(CarBrowse.TAB_HOME, "Home", R.drawable.ic_car_home, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED, gridExtras()),
        tabItem(CarBrowse.TAB_RECENTS, "Recents", R.drawable.ic_car_recents, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED),
        tabItem(CarBrowse.TAB_ARTISTS, "Artists", R.drawable.ic_car_artists, MediaMetadata.MEDIA_TYPE_FOLDER_ARTISTS),
        tabItem(CarBrowse.TAB_LIBRARY, "Library", R.drawable.ic_car_library, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED),
    )

    private fun categoryItem(row: Discovery.Row<Kept>, usedArt: MutableSet<String> = mutableSetOf(),
                             group: String = BROWSE_CATEGORIES): MediaItem {
        val representative = CarBrowse.pickCategoryArtSong(row.songs, usedArt)
        val art = if (representative != null) CarArt.songUri(this, representative)
            else CarArt.cardUri(this, "category", row.key, row.title)
        return MediaItem.Builder().setMediaId(CarBrowse.CATEGORY + row.key).setMediaMetadata(MediaMetadata.Builder()
            .setTitle(row.title)
            .setSubtitle(if (row.songs.size == 1) "1 song" else "${row.songs.size} songs")
            .setArtworkUri(art).setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED)
            .setExtras(listExtras(group)).build()).build()
    }

    private fun artistItem(group: CarBrowse.ArtistGroup): MediaItem {
        val art = when (val picked = CarBrowse.pickArtistArt(group)) {
            is CarBrowse.ArtistArt.Singer -> CarArt.singerUri(this, picked.path, group.name)
            is CarBrowse.ArtistArt.Song -> CarArt.songUri(this, picked.song)
            CarBrowse.ArtistArt.Card -> CarArt.cardUri(this, "artist", group.id, group.name)
        }
        val subtitle = if (group.songs.size == 1) "1 song" else "${group.songs.size} songs"
        return MediaItem.Builder().setMediaId(group.id).setMediaMetadata(MediaMetadata.Builder()
            .setTitle(group.name)
            .setSubtitle(subtitle)
            .setArtworkUri(art)
            .setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_ARTIST)
            .setExtras(listExtras())
            .build()).build()
    }

    /** A stem of a song: the file on the phone if downloaded, else on the website (through the cache). */
    private fun stem(k: Kept, name: String, b: MediaItem.Builder): MediaItem.Builder {
        val file = java.io.File(k.dir, name)
        return if (file.isFile) b.setUri(Uri.fromFile(file))
        else b.setUri(CarCache.url(store.site, k.id, name)).setCustomCacheKey(CarCache.key(k.id, name, k.md5[name]))
    }

    /** The singer's voice for a song being played (null: the song plays without it). */
    private fun voiceItem(music: MediaItem): MediaItem? {
        val k = store.find(music.mediaId) ?: return null
        if (!k.vocals.isFile && (store.site.isEmpty() || k.gone)) return null
        return stem(k, "vocals.mp3", MediaItem.Builder().setMediaId("${k.id}/vocals")).build()
    }

    private fun item(k: Kept, mediaId: String = k.id, groupTitle: String? = null): MediaItem = stem(k, "instrumental.mp3", MediaItem.Builder())
        .setMediaId(mediaId)
        .setMediaMetadata(MediaMetadata.Builder()
            .setTitle(k.title).setArtist(k.artist)
            .setArtworkUri(CarArt.songUri(this, k))
            .setDurationMs((k.duration * 1000).toLong())
            .setIsPlayable(true).setIsBrowsable(false).setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC)
            .setExtras(Bundle().apply {
                if (groupTitle != null) putString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE, groupTitle)
                // The car marks the songs that play without the internet.
                if (CarCache.offline(this@CarService, k)) putLong(EXTRA_DOWNLOAD_STATUS, STATUS_DOWNLOADED)
            })
            .build())
        .build()

    /** Every song the car can play: downloaded ones, and the website's (streamed). */
    private fun playableSongs(): List<Kept> {
        val online = store.site.isNotEmpty()
        return store.library().filter { (online && !it.gone) || it.instrumental.isFile }
    }

    private fun offlineSongs(): List<Kept> = playableSongs().filter { CarCache.offline(this, it) }

    private fun downloadedFolder(offline: List<Kept>): MediaItem {
        val count = offline.size
        val art = CarBrowse.pickCategoryArtSong(offline, mutableSetOf())?.let { CarArt.songUri(this, it) }
            ?: CarArt.cardUri(this, "offline", CarBrowse.DOWNLOADED, "Without internet", preferNote = true)
        return MediaItem.Builder().setMediaId(CarBrowse.DOWNLOADED).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Without internet")
            .setSubtitle(if (count == 1) "1 song on this phone" else "$count songs on this phone")
            .setArtworkUri(art)
            .setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED)
            .setExtras(listExtras())
            .build()).build()
    }

    private fun find(query: String): List<MediaItem> {
        val words = query.lowercase().split(Regex("\\s+")).filter { it.isNotBlank() }
        return playableSongs().filter { k -> words.all { w -> "${k.title} ${k.artist}".lowercase().contains(w) } }.map { item(it) }
    }

    private fun paginate(items: List<MediaItem>, page: Int, pageSize: Int): List<MediaItem> {
        val from = (page * pageSize).coerceAtMost(items.size)
        return items.subList(from, (from + pageSize).coerceAtMost(items.size))
    }

    // MediaMetadata equality ignores extras, including a moved section boundary.
    private data class BrowseRow(val id: String, val metadata: MediaMetadata, val downloaded: Boolean, val group: String?)

    private inner class Library : MediaLibrarySession.Callback {
        private val displayed = mutableMapOf<String, List<BrowseRow>>()
        private val defaultLayout = getString(R.string.car_home_layout)
        private val layout get() = store.playerSettings.optString("car_home_layout", defaultLayout)
        private var lastLayout: String? = null

        fun refreshLayout() {
            if (CarBrowse.TAB_HOME in displayed && layout != lastLayout) {
                reload { it == CarBrowse.TAB_HOME }
            }
        }

        /** A slot can expand to several private playlists or languages, or be absent today. */
        private fun homeItems(songs: List<Kept>): List<MediaItem> {
            if (songs.isEmpty()) return emptyList()
            val requested = layout
            val order = CarBrowse.homeOrder(requested, defaultLayout)
            if (order == null && lastLayout != requested) {
                Log.e(LOG, "Invalid Android Auto Home order, displaying default layout (fallback=true)")
                android.widget.Toast.makeText(this@CarService,
                    "Using the default car layout. Reset it in Settings → Android Auto.", android.widget.Toast.LENGTH_LONG).show()
            }
            lastLayout = requested
            val rows = categories(songs)
            val picks = rows.first().songs
            val folders = rows.drop(1).groupBy { CarBrowse.homeSlot(it.key) }
            val usedArt = mutableSetOf<String>()
            return buildList {
                var group = ""
                for (key in order ?: defaultLayout.split(' ')) {
                    when {
                        key == "quick:" -> group = "Quick play"
                        key == "picks:" -> group = rows.first().title
                        key == "browse:" -> group = BROWSE_CATEGORIES
                        key.startsWith("action:") -> shortcut(key, songs, group)?.let { add(it) }
                        key.startsWith("pick") -> picks.getOrNull(key.removePrefix("pick").toInt() - 1)?.let {
                            add(item(it, CarBrowse.selection("picks", it.id), group))
                        }
                        else -> folders[key].orEmpty().forEach { add(categoryItem(it, usedArt, group)) }
                    }
                }
            }
        }

        private fun remember(parent: String, items: List<MediaItem>): Boolean {
            val rows = items.map {
                val extras = it.mediaMetadata.extras
                BrowseRow(it.mediaId, it.mediaMetadata, extras?.containsKey(EXTRA_DOWNLOAD_STATUS) == true,
                    extras?.getString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE))
            }
            return displayed.put(parent, rows) != rows
        }

        /** A notification can reset the car's scroll position. Compare the actual rows, including
         * shortcuts and folder headers, before asking Android Auto to replace an open list. */
        fun reload(affected: (String) -> Boolean = { true }) {
            val active = session ?: return
            for (parent in displayed.keys.filter(affected)) {
                val items = children(parent) ?: continue
                if (remember(parent, items)) active.notifyChildrenChanged(parent, items.size, null)
            }
        }

        private val root = MediaItem.Builder().setMediaId(CarBrowse.ROOT).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Karaoke").setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()).build()

        private val recentRoot = MediaItem.Builder().setMediaId(CarBrowse.RECENT_ROOT).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Recent").setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()).build()

        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo): MediaSession.ConnectionResult =
            MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailableSessionCommands(MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS
                    .buildUpon().add(TOGGLE_DJ).add(TOGGLE_SHUFFLE).add(LOUDER).add(QUIETER).build())
                .build()

        override fun onPostConnect(session: MediaSession, controller: MediaSession.ControllerInfo) {
            // A warm service with an item skips onPlaybackResumption entirely. Retire a
            // paused non-radio queue on a new car connection. Only a later Play can start audio.
            if (session.isAutoCompanionController(controller) && !radio.on && !player.playWhenReady &&
                player.currentMediaItem != null && preferRadio() &&
                session.connectedControllers.none { it != controller && session.isAutoCompanionController(it) }) {
                player.clearMediaItems()
            }
        }

        override fun onDisconnected(session: MediaSession, controller: MediaSession.ControllerInfo) {
            if (session.isAutoCompanionController(controller) && radio.on) {
                savePlayback(stems.player.currentMediaItem?.mediaId, stems.player.currentPosition, recordHistory = false)
            }
        }

        override fun onCustomCommand(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     command: SessionCommand, args: Bundle): ListenableFuture<SessionResult> {
            when (command) {
                TOGGLE_DJ -> toggleDj()
                TOGGLE_SHUFFLE -> toggleShuffle()
                LOUDER -> singer(step)
                QUIETER -> singer(-step)
                else -> return Futures.immediateFuture(SessionResult(SessionError.ERROR_NOT_SUPPORTED))
            }
            return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
        }

        override fun onGetLibraryRoot(session: MediaLibrarySession, browser: MediaSession.ControllerInfo,
                                      params: LibraryParams?): ListenableFuture<LibraryResult<MediaItem>> =
            if (params?.isRecent == true) Futures.immediateFuture(LibraryResult.ofItem(recentRoot, params))
            else Futures.immediateFuture(LibraryResult.ofItem(root, rootParams()))

        override fun onGetChildren(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, parentId: String,
                                   page: Int, pageSize: Int, params: LibraryParams?): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> {
            refresh() // the car is looking: show it the website's newest songs soon
            val items = children(parentId) ?: return Futures.immediateFuture(LibraryResult.ofError(SessionError.ERROR_BAD_VALUE))
            if (parentId != CarBrowse.ROOT) remember(parentId, items)
            if (parentId != CarBrowse.ROOT && parentId != CarBrowse.RECENT_ROOT) {
                player.openList(parentId, resources.getInteger(R.integer.car_browse_hold_ms).toLong())
            }
            return Futures.immediateFuture(LibraryResult.ofItemList(paginate(items, page, pageSize), params))
        }

        override fun onUnsubscribe(session: MediaLibrarySession, browser: MediaSession.ControllerInfo,
                                   parentId: String): ListenableFuture<LibraryResult<Void>> {
            if (session.getSubscribedControllers(parentId).none { it != browser }) {
                displayed.remove(parentId)
                player.leaveList(parentId)
            }
            return super.onUnsubscribe(session, browser, parentId)
        }

        private fun children(parentId: String): List<MediaItem>? =
            when {
                parentId == CarBrowse.ROOT -> tabs()
                parentId == CarBrowse.RECENT_ROOT -> {
                    val songs = playableSongs()
                    if (preferRadio()) listOfNotNull(radioItem(songs))
                    else {
                        val plan = CarBrowse.resumePlan(songs,
                            prefs.getString(PREF_LAST_SONG, null), prefs.getLong(PREF_LAST_POS_MS, 0L))
                        if (plan != null) listOf(item(plan.songs[plan.startIndex])) else emptyList()
                    }
                }
                parentId == CarBrowse.TAB_HOME -> homeItems(playableSongs())
                parentId == CarBrowse.ACTION_SINGERS ->
                    CarBrowse.artists(playableSongs()).map(::artistItem)
                parentId.startsWith(CarBrowse.CATEGORY) -> {
                    val key = parentId.removePrefix(CarBrowse.CATEGORY)
                    val row = categories().firstOrNull { it.key == key }
                    val list = row?.songs.orEmpty()
                    val header = if (row != null && list.size >= 3) listOf(
                        actionItem(CarBrowse.ACTION_SHUFFLE_CATEGORY + key, "Shuffle ${row.title}", "${list.size} songs", "shuffle")
                    ) else emptyList()
                    header + list.map { item(it, mediaId = CarBrowse.selection(key, it.id)) }
                }
                parentId == CarBrowse.TAB_RECENTS -> {
                    val all = playableSongs()
                    // A deliberate pick from the library, even if that song is also in the radio queue.
                    listOfNotNull(radioItem(all)) + CarBrowse.recents(all, recentIds()).map {
                        item(it, CarBrowse.selection("library", it.id))
                    }
                }
                parentId == CarBrowse.TAB_ARTISTS ->
                    CarBrowse.artists(playableSongs()).map(::artistItem)
                parentId.startsWith(CarBrowse.ARTIST_PREFIX) -> {
                    val all = playableSongs()
                    val group = CarBrowse.artists(all).firstOrNull { it.id == parentId }
                    val list = group?.songs.orEmpty()
                    val header = if (group != null && list.size >= 3) listOf(
                        actionItem(CarBrowse.ACTION_SHUFFLE_ARTIST + group.id, "Shuffle ${group.name}", "${list.size} songs", "shuffle"),
                        actionItem(CarBrowse.ACTION_DJ_ARTIST + group.id, "DJ from ${group.name}", "Similar mood radio", "dj"),
                    ) else emptyList()
                    header + list.map { item(it) }
                }
                parentId == CarBrowse.TAB_LIBRARY ->
                    listOf(downloadedFolder(offlineSongs())) +
                        CarBrowse.libraryAlphabetical(playableSongs()).map { item(it) }
                parentId == CarBrowse.DOWNLOADED -> {
                    val list = offlineSongs()
                    val header = if (list.size >= 3) listOf(
                        actionItem(CarBrowse.ACTION_SHUFFLE_OFFLINE, "Shuffle offline songs", "${list.size} songs", "shuffle")
                    ) else emptyList()
                    header + list.map { item(it) }
                }
                else -> null
            }

        override fun onGetItem(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, mediaId: String): ListenableFuture<LibraryResult<MediaItem>> {
            val found = tabs().firstOrNull { it.mediaId == mediaId }
                ?: (if (mediaId.startsWith("action:")) shortcut(mediaId, playableSongs()) else null)
                ?: store.find(CarBrowse.songId(mediaId))?.let { item(it, mediaId = mediaId) }
                ?: categories().firstOrNull { CarBrowse.CATEGORY + it.key == mediaId }?.let { categoryItem(it) }
            return Futures.immediateFuture(found?.let { LibraryResult.ofItem(it, null) }
                ?: LibraryResult.ofError(SessionError.ERROR_BAD_VALUE))
        }

        override fun onSearch(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, query: String,
                              params: LibraryParams?): ListenableFuture<LibraryResult<Void>> {
            session.notifySearchResultChanged(browser, query, find(query).size, params)
            return Futures.immediateFuture(LibraryResult.ofVoid())
        }

        override fun onGetSearchResult(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, query: String,
                                       page: Int, pageSize: Int, params: LibraryParams?) =
            Futures.immediateFuture(LibraryResult.ofItemList(paginate(find(query), page, pageSize), params))

        /** The same station entry point for a fresh Play request and the radio tile.
         * Only a fresh programme needs an opening. Rebuild the tail for the current time slot. */
        private fun startStation(all: List<Kept>, resume: Boolean): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val saved = if (resume) radioBookmark(all) else null
            radioOn(resuming = saved != null)
            val pool = radio.songs(all)
            val recent = recentIds()
            val seed = saved?.first ?: radio.rotation?.queue(pool, recent, djArtistGap)?.firstOrNull()
                ?: pool.filter { it.id !in recent }.randomOrNull() ?: pool.random()
            // Disconnecting during the opening should resume its announced song, never
            // migrate a previously selected library song as the station's bookmark.
            prefs.edit().putBoolean(PREF_RADIO, true).putString(PREF_RADIO_SONG, seed.id)
                .putLong(PREF_RADIO_POS_MS, saved?.second ?: 0L).apply()
            val queue = CarDj.djQueue(seed, pool, recent, count = djQueueSize, topK = djTopK,
                artistGap = djArtistGap, rotation = radio.rotation).map { item(it) }
            if (saved != null) return Futures.immediateFuture(
                MediaSession.MediaItemsWithStartPosition(queue, 0, saved.second))
            val future = SettableFuture.create<MediaSession.MediaItemsWithStartPosition>()
            radio.prepareOpening(seed.id) { intro ->
                future.set(MediaSession.MediaItemsWithStartPosition(listOfNotNull(intro) + queue, 0, C.TIME_UNSET))
            }
            return future
        }

        override fun onPlaybackResumption(mediaSession: MediaSession, controller: MediaSession.ControllerInfo,
                                          isForPlayback: Boolean): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val songs = playableSongs()
            val plan = CarBrowse.resumePlan(songs, prefs.getString(PREF_LAST_SONG, null), prefs.getLong(PREF_LAST_POS_MS, 0L))
                ?: return Futures.immediateFailedFuture(UnsupportedOperationException("No songs for the car yet: open Songs for the car on the phone"))
            val station = radioItem(songs)
            if (station != null && (store.playerSettings.optBoolean("car_resume_radio") || prefs.getBoolean(PREF_RADIO, false))) {
                if (isForPlayback) return startStation(songs, resume = true)
                // The dashboard may request metadata without requesting playback.
                val saved = radioBookmark(songs)
                val preview = saved?.let { item(it.first) } ?: station
                return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(
                    listOf(preview), 0, saved?.second ?: C.TIME_UNSET))
            }
            return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(
                plan.songs.map { item(it) }, plan.startIndex, plan.positionMs))
        }

        /** A song picked in the car (or asked for by voice), or a DJ/Shuffle/Surprise action. */
        override fun onSetMediaItems(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     mediaItems: MutableList<MediaItem>, startIndex: Int, startPositionMs: Long,
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val asked = mediaItems.singleOrNull()
            val askedId = asked?.mediaId
            if (radio.on) {
                val exo = stems.player
                val queue = (0 until exo.mediaItemCount).map { exo.getMediaItemAt(it) }
                val target = CarBrowse.radioTarget(queue.map { it.mediaId }, mediaItems.map { it.mediaId },
                    startIndex, mediaItems.any { it.requestMetadata.searchQuery != null })
                if (target != null) {
                    return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(
                        queue, target, startPositionMs))
                }
            }
            if (askedId == CarBrowse.ACTION_RADIO) {
                val songs = playableSongs()
                if (songs.isEmpty() || stationName() == null)
                    return Futures.immediateFailedFuture(IllegalStateException("Radio unavailable"))
                return startStation(songs, resume = preferRadio() && (!radio.on || !player.playWhenReady))
            }
            radioOff()
            if (askedId != null) resolveAction(askedId)?.let { return Futures.immediateFuture(it) }
            val selected = askedId?.takeIf(CarBrowse::isSelection)
            val all = playableSongs()
            val query = asked?.requestMetadata?.searchQuery
            val wanted = when {
                query != null -> find(query).firstOrNull()?.mediaId ?: all.firstOrNull()?.id // "play some karaoke"
                askedId != null -> CarBrowse.songId(askedId)
                else -> null
            }
            if (wanted != null && djMode) {
                val seed = all.firstOrNull { it.id == wanted }
                if (seed != null) {
                    val queue = CarDj.djQueue(seed, all, recentIds(), count = djQueueSize, topK = djTopK, artistGap = djArtistGap)
                    return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(queue.map { item(it) }, 0, C.TIME_UNSET))
                }
            }
            val queue = selected?.let { CarBrowse.queue(it, categories(all)) }?.map { item(it) } ?: all.map { item(it) }
            if (wanted != null && queue.any { it.mediaId == wanted }) {
                return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(queue, queue.indexOfFirst { it.mediaId == wanted }, C.TIME_UNSET))
            }
            val resolved = mediaItems.mapNotNull { store.find(CarBrowse.songId(it.mediaId))?.let { k -> item(k) } }
            if (resolved.isEmpty()) Log.e(LOG, "the car asked for songs that are not on the phone or the website: ${mediaItems.map { it.mediaId }}")
            return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(resolved, 0, startPositionMs))
        }

        private fun resolveAction(id: String): MediaSession.MediaItemsWithStartPosition? {
            val all = playableSongs()
            if (all.isEmpty()) return null
            val list: List<Kept> = when {
                id == CarBrowse.ACTION_DJ -> {
                    djMode = true
                    stems.player.shuffleModeEnabled = false
                    session?.setMediaButtonPreferences(buttons())
                    val curId = stems.player.currentMediaItem?.mediaId ?: prefs.getString(PREF_LAST_SONG, null)
                    val cur = all.firstOrNull { it.id == curId }
                    if (cur != null && stems.player.isPlaying) {
                        CarDj.djQueue(cur, all, recentIds(), count = djQueueSize, topK = djTopK, artistGap = djArtistGap, includeSeed = false)
                            .ifEmpty { listOf(cur) }
                    } else {
                        val seed = cur ?: all.random()
                        CarDj.djQueue(seed, all, recentIds(), count = djQueueSize, topK = djTopK, artistGap = djArtistGap)
                    }
                }
                id == CarBrowse.ACTION_SURPRISE -> {
                    djMode = false
                    stems.player.shuffleModeEnabled = false
                    session?.setMediaButtonPreferences(buttons())
                    CarDj.surpriseQueue(all, recentIds())
                }
                id == CarBrowse.ACTION_SHUFFLE_ALL -> {
                    djMode = false
                    stems.player.shuffleModeEnabled = true
                    session?.setMediaButtonPreferences(buttons())
                    CarDj.shuffleQueue(all)
                }
                id == CarBrowse.ACTION_SHUFFLE_OFFLINE -> {
                    djMode = false
                    stems.player.shuffleModeEnabled = true
                    session?.setMediaButtonPreferences(buttons())
                    CarDj.shuffleQueue(offlineSongs())
                }
                id.startsWith(CarBrowse.ACTION_SHUFFLE_ARTIST) -> {
                    djMode = false
                    stems.player.shuffleModeEnabled = true
                    session?.setMediaButtonPreferences(buttons())
                    val artistId = id.removePrefix(CarBrowse.ACTION_SHUFFLE_ARTIST)
                    CarDj.shuffleQueue(CarBrowse.artistSongs(all, artistId))
                }
                id.startsWith(CarBrowse.ACTION_DJ_ARTIST) -> {
                    djMode = true
                    stems.player.shuffleModeEnabled = false
                    session?.setMediaButtonPreferences(buttons())
                    val artistId = id.removePrefix(CarBrowse.ACTION_DJ_ARTIST)
                    val seed = CarBrowse.artistSongs(all, artistId).randomOrNull() ?: return null
                    CarDj.djQueue(seed, all, recentIds(), count = djQueueSize, topK = djTopK, artistGap = djArtistGap)
                }
                id.startsWith(CarBrowse.ACTION_SHUFFLE_CATEGORY) -> {
                    djMode = false
                    stems.player.shuffleModeEnabled = true
                    session?.setMediaButtonPreferences(buttons())
                    val key = id.removePrefix(CarBrowse.ACTION_SHUFFLE_CATEGORY)
                    CarDj.shuffleQueue(categories(all).firstOrNull { it.key == key }?.songs.orEmpty())
                }
                else -> return null
            }
            if (list.isEmpty()) return null
            return MediaSession.MediaItemsWithStartPosition(list.map { item(it) }, 0, C.TIME_UNSET)
        }

        override fun onAddMediaItems(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     mediaItems: MutableList<MediaItem>): ListenableFuture<MutableList<MediaItem>> =
            Futures.immediateFuture(mediaItems.flatMap { m ->
                m.requestMetadata.searchQuery?.let { find(it) } ?: listOfNotNull(store.find(CarBrowse.songId(m.mediaId))?.let { item(it) })
            }.toMutableList())
    }

    private companion object {
        const val LOG = "KaraokeCar"
        const val BROWSE_CATEGORIES = "Browse categories"
        const val EXTRA_CONTENT_STYLE_SUPPORTED = "android.media.browse.CONTENT_STYLE_SUPPORTED"
        const val PREF_RECENTS = "recent_ids"
        const val PREF_PLAYS = "plays_waiting" // PlaysOutbox
        const val PREF_LAST_SONG = "last_song"
        const val PREF_LAST_POS_MS = "last_pos_ms"
        const val PREF_RADIO_SINGER = "radio_singer"
        const val PREF_RADIO = "resume_radio"
        const val PREF_RADIO_SONG = "radio_song"
        const val PREF_RADIO_POS_MS = "radio_pos_ms"
        // MediaDescriptionCompat.EXTRA_DOWNLOAD_STATUS / STATUS_DOWNLOADED: the car shows a "downloaded" mark.
        const val EXTRA_DOWNLOAD_STATUS = "android.media.extra.DOWNLOAD_STATUS"
        const val STATUS_DOWNLOADED = 2L
        val TOGGLE_DJ = SessionCommand("car.dj", Bundle.EMPTY)
        val TOGGLE_SHUFFLE = SessionCommand("car.shuffle", Bundle.EMPTY)
        val LOUDER = SessionCommand("singer.louder", Bundle.EMPTY)
        val QUIETER = SessionCommand("singer.quieter", Bundle.EMPTY)
    }
}

/** The songs' pictures, for the car's list (Android Auto can't read the app's own files). */
class CarArt : ContentProvider() {
    override fun onCreate() = true

    /**
     * Three-tier artwork lookup so Android Auto never gets a broken image / warning triangle:
     * 1. Song's embedded thumbnail (`thumb.jpg`), downloaded or fetched & cached.
     * 2. Singer's portrait (`/singers/<file>.jpg`), fetched & cached.
     * 3. Generated gradient cover card matching Karaoke's color palette, cached on disk.
     */
    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val ctx = context ?: throw FileNotFoundException(uri.toString())
        val segments = uri.pathSegments
        val file = when {
            segments.size == 2 && segments[0] == "song" -> songArt(ctx, segments[1])
            segments.size == 1 -> songArt(ctx, segments[0]) // legacy /<id> URIs
            segments.size == 2 && segments[0] == "singer" -> singerArt(ctx, segments[1], uri.getQueryParameter("label").orEmpty())
            segments.size == 3 && segments[0] == "card" -> CarCache.artCard(
                ctx, segments[1], segments[2],
                primaryLabel = uri.getQueryParameter("label").orEmpty(),
                preferNote = uri.getQueryParameter("note") == "1",
                glyph = uri.getQueryParameter("g").orEmpty(),
            )
            else -> throw FileNotFoundException(uri.toString())
        }
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    private fun songArt(ctx: Context, rawId: String): java.io.File {
        val id = rawId.takeIf { Regex("\\w+").matches(it) } ?: throw FileNotFoundException(rawId)
        val store = carStore(ctx)
        val k = store.find(id) ?: store.song(id) ?: throw FileNotFoundException(id)
        val site = store.site
        if (CarBrowse.hasSongThumb(k)) {
            val thumb = try { CarCache.thumb(ctx, site, k)?.let { CarCache.carPhoto(ctx, it) } } catch (e: Exception) {
                Log.e("KaraokeCar", "Song cover unavailable, using portrait or monogram (song=$id, fallback=true, reason=${e.javaClass.simpleName})")
                null
            }
            if (thumb != null) return thumb
        }
        if (k.singerPicture.isNotBlank()) {
            val singer = portrait(ctx, site, k.singerPicture)
            if (singer != null) return singer
        }
        return CarCache.artCard(ctx, "song", "${k.id}${k.title}", k.artist.ifBlank { k.title }, k.title)
    }

    private fun portrait(ctx: Context, site: String, path: String) =
        try {
            CarCache.singerPicture(ctx, site, path)?.let { CarCache.carPhoto(ctx, it) }
        } catch (e: Exception) {
            Log.e("KaraokeCar", "Artist portrait unavailable, using monogram (fallback=true, reason=${e.javaClass.simpleName})")
            null
        }

    private fun singerArt(ctx: Context, name: String, label: String): java.io.File {
        if (!Regex("[a-zA-Z0-9_.-]+[.]jpg").matches(name)) throw FileNotFoundException(name)
        return portrait(ctx, carStore(ctx).site, "/singers/$name") ?: CarCache.artCard(ctx, "artist", name, label)
    }

    override fun getType(uri: Uri) = "image/jpeg"
    override fun query(uri: Uri, p: Array<out String>?, s: String?, a: Array<out String>?, o: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<out String>?) = 0
    override fun update(uri: Uri, v: ContentValues?, s: String?, a: Array<out String>?) = 0

    companion object {
        private fun base(context: Context) = Uri.Builder()
            .scheme(ContentResolver.SCHEME_CONTENT)
            .authority("${context.packageName}.carart")

        fun songUri(context: Context, k: Kept): Uri = base(context)
            .appendPath("song").appendPath(k.id)
            .appendQueryParameter("v", "square-${CarBrowse.songArtTag(k)}")
            .build()

        fun singerUri(context: Context, path: String, label: String): Uri = base(context)
            .appendPath("singer").appendPath(path.substringAfterLast('/'))
            .appendQueryParameter("v", "square")
            .appendQueryParameter("label", label)
            .build()

        fun cardUri(context: Context, kind: String, key: String, label: String,
                    preferNote: Boolean = false, glyph: String = ""): Uri =
            base(context).appendPath("card").appendPath(kind).appendPath(key)
                .appendQueryParameter("label", label)
                .apply {
                    if (preferNote) appendQueryParameter("note", "1")
                    if (glyph.isNotEmpty()) appendQueryParameter("g", glyph)
                }
                .build()
    }
}
