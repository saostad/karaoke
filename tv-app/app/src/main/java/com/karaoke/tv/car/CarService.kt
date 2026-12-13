package com.karaoke.tv.car

import android.content.ContentProvider
import android.content.ContentResolver
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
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
import com.karaoke.tv.R
import java.io.File
import java.io.FileNotFoundException

/** Where the songs for the car are kept on the phone. */
fun carStore(context: Context) = Store(File(context.filesDir, "car"))

/**
 * Karaoke in Android Auto: the songs kept on the phone (Songs for the car), played without the
 * internet, with the lyrics on the car's screen (LyricsPlayer) and Singer louder / quieter
 * buttons. Shows top tabs (Home, Recents, Artists, Library) with artwork grids, and remembers
 * the last played song so Android Auto's dashboard widget is ready when the car starts.
 */
@OptIn(UnstableApi::class)
class CarService : MediaLibraryService() {
    private lateinit var store: Store
    private lateinit var stems: Stems
    private lateinit var player: LyricsPlayer
    private var session: MediaLibrarySession? = null
    private val prefs by lazy { getSharedPreferences("car", MODE_PRIVATE) }
    private val step by lazy { resources.getInteger(R.integer.car_singer_step) / 100f }

    override fun onCreate() {
        super.onCreate()
        store = carStore(this)
        val start = prefs.getInt("singer", resources.getInteger(R.integer.car_singer_start)) / 100f
        stems = Stems(this, start) { item -> store.song(item.mediaId)?.vocals?.takeIf { it.isFile } }
        stems.player.addListener(object : Player.Listener {
            override fun onPlayerError(error: PlaybackException) {
                Log.e(LOG, "a song for the car can't be played (song=${stems.player.currentMediaItem?.mediaId})", error)
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                if (mediaItem != null) savePlayback(mediaItem.mediaId, 0L, recordHistory = true)
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (!isPlaying) {
                    savePlayback(stems.player.currentMediaItem?.mediaId,
                        stems.player.currentPosition.coerceAtLeast(0L), recordHistory = false)
                }
            }
        })
        player = LyricsPlayer(stems.player, store, LyricCard(resources.getInteger(R.integer.car_card_px)),
            resources.getInteger(R.integer.car_lyrics_check_ms).toLong())
        session = MediaLibrarySession.Builder(this, player, Library())
            .setMediaButtonPreferences(buttons()).build()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo) = session

    override fun onTaskRemoved(rootIntent: android.content.Intent?) {
        if (!player.playWhenReady || player.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        savePlayback(stems.player.currentMediaItem?.mediaId,
            stems.player.currentPosition.coerceAtLeast(0L), recordHistory = false)
        player.stopLyrics()
        session?.run { player.release(); release() }
        session = null
        super.onDestroy()
    }

    // ---------- playback history & resumption ----------
    private fun recentIds(): List<String> = CarBrowse.parseRecents(prefs.getString(PREF_RECENTS, null))

    private fun savePlayback(songId: String?, positionMs: Long, recordHistory: Boolean) {
        if (songId.isNullOrBlank()) return
        val editor = prefs.edit()
            .putString(PREF_LAST_SONG, songId)
            .putLong(PREF_LAST_POS_MS, positionMs.coerceAtLeast(0L))
        if (recordHistory) {
            val updated = CarBrowse.recordRecent(recentIds(), songId)
            editor.putString(PREF_RECENTS, CarBrowse.serializeRecents(updated))
        }
        editor.apply()
        if (recordHistory) {
            val count = playableSongs().size
            session?.notifyChildrenChanged(CarBrowse.TAB_HOME, count, null)
            session?.notifyChildrenChanged(CarBrowse.TAB_RECENTS, count, null)
            session?.notifyChildrenChanged(CarBrowse.RECENT_ROOT, if (count > 0) 1 else 0, null)
        }
    }

    // ---------- the singer's voice ----------
    private fun buttons(): ImmutableList<CommandButton> {
        val now = (stems.singer * 100).toInt()
        return ImmutableList.of(
            CommandButton.Builder(CommandButton.ICON_MINUS).setSessionCommand(QUIETER)
                .setDisplayName("Singer quieter ($now%)").build(),
            CommandButton.Builder(CommandButton.ICON_PLUS).setSessionCommand(LOUDER)
                .setDisplayName("Singer louder ($now%)").build())
    }

    private fun singer(by: Float) {
        stems.setSinger(Math.round((stems.singer + by) * 100) / 100f)
        prefs.edit().putInt("singer", (stems.singer * 100).toInt()).apply()
        session?.setMediaButtonPreferences(buttons())
    }

    // ---------- what the car lists ----------
    private fun gridExtras(groupTitle: String? = null): Bundle = Bundle().apply {
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
        if (groupTitle != null) putString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE, groupTitle)
    }

    private fun rootParams(): LibraryParams = LibraryParams.Builder().setExtras(Bundle().apply {
        putBoolean(EXTRA_CONTENT_STYLE_SUPPORTED, true)
        putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM)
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

    private fun tabItem(id: String, title: String, iconRes: Int, mediaType: Int): MediaItem =
        MediaItem.Builder().setMediaId(id).setMediaMetadata(MediaMetadata.Builder()
            .setTitle(title)
            .setArtworkUri(iconUri(iconRes))
            .setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(mediaType)
            .setExtras(gridExtras())
            .build()).build()

    private fun tabs(): List<MediaItem> = listOf(
        tabItem(CarBrowse.TAB_HOME, "Home", R.drawable.ic_car_home, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED),
        tabItem(CarBrowse.TAB_RECENTS, "Recents", R.drawable.ic_car_recents, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED),
        tabItem(CarBrowse.TAB_ARTISTS, "Artists", R.drawable.ic_car_artists, MediaMetadata.MEDIA_TYPE_FOLDER_ARTISTS),
        tabItem(CarBrowse.TAB_LIBRARY, "Library", R.drawable.ic_car_library, MediaMetadata.MEDIA_TYPE_FOLDER_MIXED),
    )

    private fun artistItem(group: CarBrowse.ArtistGroup): MediaItem {
        val art = group.songs.firstNotNullOfOrNull { k -> k.thumb?.let { CarArt.uri(this, k.id) } }
        val subtitle = if (group.songs.size == 1) "1 song" else "${group.songs.size} songs"
        return MediaItem.Builder().setMediaId(group.id).setMediaMetadata(MediaMetadata.Builder()
            .setTitle(group.name)
            .setSubtitle(subtitle)
            .setArtworkUri(art)
            .setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_ARTIST)
            .setExtras(gridExtras())
            .build()).build()
    }

    private fun item(k: Kept, groupTitle: String? = null): MediaItem = MediaItem.Builder()
        .setMediaId(k.id)
        .setUri(Uri.fromFile(k.instrumental))
        .setMediaMetadata(MediaMetadata.Builder()
            .setTitle(k.title).setArtist(k.artist)
            .setArtworkUri(k.thumb?.let { CarArt.uri(this, k.id) })
            .setDurationMs((k.duration * 1000).toLong())
            .setIsPlayable(true).setIsBrowsable(false).setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC)
            .apply { if (groupTitle != null) setExtras(Bundle().apply { putString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE, groupTitle) }) }
            .build())
        .build()

    private fun playableSongs(): List<Kept> = store.songs().filter { it.instrumental.isFile }

    private fun songs(): List<MediaItem> = playableSongs().map { item(it) }

    private fun find(query: String): List<MediaItem> {
        val words = query.lowercase().split(Regex("\\s+")).filter { it.isNotBlank() }
        return playableSongs().filter { k -> words.all { w -> "${k.title} ${k.artist}".lowercase().contains(w) } }.map { item(it) }
    }

    private fun paginate(items: List<MediaItem>, page: Int, pageSize: Int): List<MediaItem> {
        val from = (page * pageSize).coerceAtMost(items.size)
        return items.subList(from, (from + pageSize).coerceAtMost(items.size))
    }

    private inner class Library : MediaLibrarySession.Callback {
        private val root = MediaItem.Builder().setMediaId(CarBrowse.ROOT).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Karaoke").setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()).build()

        private val recentRoot = MediaItem.Builder().setMediaId(CarBrowse.RECENT_ROOT).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Recent").setIsBrowsable(true).setIsPlayable(false)
            .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()).build()

        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo): MediaSession.ConnectionResult =
            MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailableSessionCommands(MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS
                    .buildUpon().add(LOUDER).add(QUIETER).build())
                .build()

        override fun onCustomCommand(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     command: SessionCommand, args: Bundle): ListenableFuture<SessionResult> {
            when (command) {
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
            val children: List<MediaItem> = when {
                parentId == CarBrowse.ROOT -> tabs()
                parentId == CarBrowse.RECENT_ROOT -> {
                    val plan = CarBrowse.resumePlan(playableSongs(),
                        prefs.getString(PREF_LAST_SONG, null), prefs.getLong(PREF_LAST_POS_MS, 0L))
                    if (plan != null) listOf(item(plan.songs[plan.startIndex])) else emptyList()
                }
                parentId == CarBrowse.TAB_HOME ->
                    CarBrowse.homeEntries(playableSongs(), recentIds()).map { item(it.song, it.group) }
                parentId == CarBrowse.TAB_RECENTS ->
                    CarBrowse.recents(playableSongs(), recentIds()).map { item(it) }
                parentId == CarBrowse.TAB_ARTISTS ->
                    CarBrowse.artists(playableSongs()).map(::artistItem)
                parentId.startsWith(CarBrowse.ARTIST_PREFIX) ->
                    CarBrowse.artistSongs(playableSongs(), parentId).map { item(it) }
                parentId == CarBrowse.TAB_LIBRARY ->
                    CarBrowse.libraryAlphabetical(playableSongs()).map { item(it) }
                else -> return Futures.immediateFuture(LibraryResult.ofError(SessionError.ERROR_BAD_VALUE))
            }
            return Futures.immediateFuture(LibraryResult.ofItemList(paginate(children, page, pageSize), params))
        }

        override fun onGetItem(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, mediaId: String): ListenableFuture<LibraryResult<MediaItem>> {
            val found = tabs().firstOrNull { it.mediaId == mediaId }
                ?: store.song(mediaId)?.let { item(it) }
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

        /** Resumes the last played song (or first song) when Android Auto starts or Play is pressed. */
        override fun onPlaybackResumption(mediaSession: MediaSession, controller: MediaSession.ControllerInfo,
                                          isForPlayback: Boolean): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val plan = CarBrowse.resumePlan(playableSongs(),
                prefs.getString(PREF_LAST_SONG, null), prefs.getLong(PREF_LAST_POS_MS, 0L))
                ?: return Futures.immediateFailedFuture(UnsupportedOperationException("No songs downloaded for the car"))
            return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(
                plan.songs.map { item(it) }, plan.startIndex, plan.positionMs))
        }

        /** A song picked in the car (or asked for by voice): play the list from it on. */
        override fun onSetMediaItems(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     mediaItems: MutableList<MediaItem>, startIndex: Int, startPositionMs: Long,
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val all = songs()
            val asked = mediaItems.singleOrNull()
            val query = asked?.requestMetadata?.searchQuery
            val wanted = when {
                query != null -> find(query).firstOrNull()?.mediaId ?: all.firstOrNull()?.mediaId // "play some karaoke"
                asked != null -> asked.mediaId
                else -> null
            }
            if (wanted != null && all.any { it.mediaId == wanted }) {
                return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(all, all.indexOfFirst { it.mediaId == wanted }, C.TIME_UNSET))
            }
            val resolved = mediaItems.mapNotNull { store.song(it.mediaId)?.let { k -> item(k) } }
            if (resolved.isEmpty()) Log.e(LOG, "the car asked for songs that are not on the phone: ${mediaItems.map { it.mediaId }}")
            return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(resolved, 0, startPositionMs))
        }

        override fun onAddMediaItems(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     mediaItems: MutableList<MediaItem>): ListenableFuture<MutableList<MediaItem>> =
            Futures.immediateFuture(mediaItems.flatMap { m ->
                m.requestMetadata.searchQuery?.let { find(it) } ?: listOfNotNull(store.song(m.mediaId)?.let { item(it) })
            }.toMutableList())
    }

    private companion object {
        const val LOG = "KaraokeCar"
        const val EXTRA_CONTENT_STYLE_SUPPORTED = "android.media.browse.CONTENT_STYLE_SUPPORTED"
        const val PREF_RECENTS = "recent_ids"
        const val PREF_LAST_SONG = "last_song"
        const val PREF_LAST_POS_MS = "last_pos_ms"
        val LOUDER = SessionCommand("singer.louder", Bundle.EMPTY)
        val QUIETER = SessionCommand("singer.quieter", Bundle.EMPTY)
    }
}

/** The songs' pictures, for the car's list (Android Auto can't read the app's own files). */
class CarArt : ContentProvider() {
    override fun onCreate() = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val id = uri.lastPathSegment?.takeIf { Regex("\\w+").matches(it) } ?: throw FileNotFoundException(uri.toString())
        val file = File(File(context!!.filesDir, "car"), "$id/thumb.jpg")
        if (!file.isFile) throw FileNotFoundException(uri.toString())
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri) = "image/jpeg"
    override fun query(uri: Uri, p: Array<out String>?, s: String?, a: Array<out String>?, o: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<out String>?) = 0
    override fun update(uri: Uri, v: ContentValues?, s: String?, a: Array<out String>?) = 0

    companion object {
        fun uri(context: Context, id: String): Uri = Uri.parse("content://${context.packageName}.carart/$id")
    }
}
