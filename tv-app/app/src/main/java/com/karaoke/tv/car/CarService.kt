package com.karaoke.tv.car

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.util.Log
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.CommandButton
import androidx.media3.session.LibraryResult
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
 * buttons. Picking a song plays the list from there, one song after another.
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
        player.stopLyrics()
        session?.run { player.release(); release() }
        session = null
        super.onDestroy()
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
    private fun item(k: Kept): MediaItem = MediaItem.Builder()
        .setMediaId(k.id)
        .setUri(Uri.fromFile(k.instrumental))
        .setMediaMetadata(MediaMetadata.Builder()
            .setTitle(k.title).setArtist(k.artist)
            .setArtworkUri(k.thumb?.let { CarArt.uri(this, k.id) })
            .setDurationMs((k.duration * 1000).toLong())
            .setIsPlayable(true).setIsBrowsable(false).setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC).build())
        .build()

    private fun songs() = store.songs().filter { it.instrumental.isFile }.map(::item)

    private fun find(query: String): List<MediaItem> {
        val words = query.lowercase().split(Regex("\\s+")).filter { it.isNotBlank() }
        return store.songs().filter { k -> words.all { w -> "${k.title} ${k.artist}".lowercase().contains(w) } }.map(::item)
    }

    private inner class Library : MediaLibrarySession.Callback {
        private val root = MediaItem.Builder().setMediaId(ROOT).setMediaMetadata(MediaMetadata.Builder()
            .setTitle("Songs").setIsBrowsable(true).setIsPlayable(false)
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
                                      params: LibraryParams?) = Futures.immediateFuture(LibraryResult.ofItem(root, params))

        override fun onGetChildren(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, parentId: String,
                                   page: Int, pageSize: Int, params: LibraryParams?): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> {
            if (parentId != ROOT) return Futures.immediateFuture(LibraryResult.ofError(SessionError.ERROR_BAD_VALUE))
            val all = songs()
            val from = (page * pageSize).coerceAtMost(all.size)
            return Futures.immediateFuture(LibraryResult.ofItemList(all.subList(from, (from + pageSize).coerceAtMost(all.size)), params))
        }

        override fun onGetItem(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, mediaId: String) =
            Futures.immediateFuture(store.song(mediaId)?.let { LibraryResult.ofItem(item(it), null) }
                ?: LibraryResult.ofError(SessionError.ERROR_BAD_VALUE))

        override fun onSearch(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, query: String,
                              params: LibraryParams?): ListenableFuture<LibraryResult<Void>> {
            session.notifySearchResultChanged(browser, query, find(query).size, params)
            return Futures.immediateFuture(LibraryResult.ofVoid())
        }

        override fun onGetSearchResult(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, query: String,
                                       page: Int, pageSize: Int, params: LibraryParams?) =
            Futures.immediateFuture(LibraryResult.ofItemList(find(query).drop(page * pageSize).take(pageSize), params))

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
                return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(all, all.indexOfFirst { it.mediaId == wanted }, androidx.media3.common.C.TIME_UNSET))
            }
            val resolved = mediaItems.mapNotNull { store.song(it.mediaId)?.let(::item) }
            if (resolved.isEmpty()) Log.e(LOG, "the car asked for songs that are not on the phone: ${mediaItems.map { it.mediaId }}")
            return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(resolved, 0, startPositionMs))
        }

        override fun onAddMediaItems(session: MediaSession, controller: MediaSession.ControllerInfo,
                                     mediaItems: MutableList<MediaItem>): ListenableFuture<MutableList<MediaItem>> =
            Futures.immediateFuture(mediaItems.flatMap { m ->
                m.requestMetadata.searchQuery?.let { find(it) } ?: listOfNotNull(store.song(m.mediaId)?.let(::item))
            }.toMutableList())
    }

    private companion object {
        const val LOG = "KaraokeCar"
        const val ROOT = "songs"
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
