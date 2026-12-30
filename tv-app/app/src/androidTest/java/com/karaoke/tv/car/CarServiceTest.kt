package com.karaoke.tv.car

import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.session.MediaBrowser
import androidx.media3.session.MediaConstants
import androidx.media3.session.MediaLibraryService.LibraryParams
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import androidx.media3.session.SessionToken
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.util.UUID
import java.util.concurrent.Callable
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/**
 * The car's player as Android Auto uses it: connect, list the songs, pick one, hear the music
 * and the voice together, see the lyrics change, turn the singer up, find a song by voice.
 */
@RunWith(AndroidJUnit4::class)
class CarServiceTest {
    private val context: Context = InstrumentationRegistry.getInstrumentation().targetContext
    private val assets = InstrumentationRegistry.getInstrumentation().context.assets
    private val root = File(context.filesDir, "car")
    private val thread = HandlerThread("browser").apply { start() }
    private val handler = Handler(thread.looper)
    private lateinit var browser: MediaBrowser
    private val homeChanges = LinkedBlockingQueue<Int>()
    private val radioFile = File(context.cacheDir, "radio/${UUID.randomUUID().toString().replace("-", "").take(16)}.mp3")
    private val cards = File(context.filesDir, "car-cache/cards")
    private val existingCards = cards.listFiles().orEmpty().toSet()

    /** Runs on the browser's thread (Media3 controllers are used from their own looper). */
    private fun <T> on(block: () -> T): T = FutureTask(Callable(block)).also { handler.post(it) }.get(10, TimeUnit.SECONDS)

    private fun lyrics(vararg lines: Triple<Double, Double, String>) = JSONObject().put("offset_ms", 0).put("lyrics",
        JSONObject().put("data", JSONObject().put("lines", org.json.JSONArray(lines.map { (s, e, t) ->
            JSONObject().put("start", s).put("end", e).put("words", org.json.JSONArray().put(JSONObject().put("text", t).put("start", s).put("end", e)))
        }))))

    @Before fun setUp() {
        root.deleteRecursively()
        context.getSharedPreferences("car", Context.MODE_PRIVATE).edit().clear().commit()
        val store = Store(root)
        store.setSite("", JSONObject().put("skip_intro", false).put("lead_in_seconds", 0.1))
        for ((id, title) in listOf("aa11" to "La Prueba", "bb22" to "Segunda")) {
            val dir = store.dir(id).apply { mkdirs() }
            for (f in listOf("instrumental.mp3", "vocals.mp3")) assets.open(f).use { i -> File(dir, f).outputStream().use { i.copyTo(it) } }
            File(dir, "song.json").writeText(lyrics(Triple(0.3, 1.8, "Primera linea"), Triple(2.4, 4.0, "Segunda linea")).toString())
            store.saved(id, title, "Prueba", 6.0, mapOf("song.json" to "\"1\""))
        }
        val token = SessionToken(context, ComponentName(context, CarService::class.java))
        browser = on {
            MediaBrowser.Builder(context, token).setApplicationLooper(thread.looper)
                .setListener(object : MediaBrowser.Listener {
                    override fun onChildrenChanged(browser: MediaBrowser, parentId: String, itemCount: Int, params: LibraryParams?) {
                        if (parentId == CarBrowse.TAB_HOME) homeChanges.add(itemCount)
                    }
                }).buildAsync()
        }.get(10, TimeUnit.SECONDS)
    }

    @After fun tearDown() {
        try {
            // The media service can outlive the test's controller. Leave both modes
            // off so the next browser doesn't silently get a DJ queue.
            val mode = on { browser.mediaButtonPreferences.map { it.displayName.toString() } }
            val presses = when {
                "Dorna Radio: On" in mode -> 2 // Radio → DJ → ordinary playback
                "DJ: On" in mode -> 1
                else -> 0
            }
            repeat(presses) {
                val result = on { browser.sendCustomCommand(SessionCommand("car.dj", Bundle.EMPTY), Bundle.EMPTY) }
                assertEquals(SessionResult.RESULT_SUCCESS, result.get(10, TimeUnit.SECONDS).resultCode)
            }
        } finally {
            on { browser.stop(); browser.clearMediaItems(); browser.release() }
            thread.quitSafely()
            radioFile.delete()
            cards.listFiles().orEmpty().filterNot { it in existingCards }.forEach { it.delete() }
            root.deleteRecursively()
            context.getSharedPreferences("car", Context.MODE_PRIVATE).edit().clear().commit()
        }
    }

    private fun children(parent: String) =
        on { browser.getChildren(parent, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!

    @Test fun openingAListKeepsThePlayingTitleStableUntilLeavingIt() {
        on { browser.setMediaItem(MediaItem.Builder().setMediaId("aa11").build()); browser.prepare(); browser.play() }
        awaitPlayer("lyrics did not start") { isPlaying && mediaMetadata.title == "Primera linea" }
        on { browser.subscribe(CarBrowse.TAB_HOME, null) }.get(10, TimeUnit.SECONDS)
        children(CarBrowse.TAB_HOME)
        awaitPlayer("browsing should show the song name") { isPlaying && mediaMetadata.title == "La Prueba" }
        on { browser.unsubscribe(CarBrowse.TAB_HOME) }.get(10, TimeUnit.SECONDS)
        awaitPlayer("lyrics did not return") { isPlaying && mediaMetadata.title == "Primera linea" }
    }

    @Test fun quickPlayLeadsTheHomeGridWithRadioFirstOnHomeAndRecents() {
        for (tab in children(CarBrowse.ROOT)) {
            val style = if (tab.mediaId == CarBrowse.TAB_HOME) MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_GRID_ITEM
                else MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM
            val extras = tab.mediaMetadata.extras!!
            assertEquals(style, extras.getInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE))
            assertEquals(style, extras.getInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE))
        }
        fun group(row: MediaItem) = row.mediaMetadata.extras?.getString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE)
        val store = carStore(context)
        val settings = JSONObject().put("radio_name", "My station")
        for (parent in listOf(CarBrowse.TAB_HOME, CarBrowse.TAB_RECENTS)) {
            store.setSite(store.site, settings.put("radio_on", false))
            val original = children(parent).map { it.mediaId }
            assertTrue(CarBrowse.ACTION_RADIO !in original)
            if (parent == CarBrowse.TAB_HOME) assertEquals(CarBrowse.ACTION_DJ, original.first())
            store.setSite(store.site, settings.put("radio_on", true))
            val rows = children(parent)
            val station = rows.first()
            assertEquals(listOf(CarBrowse.ACTION_RADIO) + original, rows.map { it.mediaId })
            if (parent == CarBrowse.TAB_HOME) {
                val quick = rows.takeWhile { group(it) == "Quick play" }
                assertEquals(listOf(CarBrowse.ACTION_RADIO, CarBrowse.ACTION_DJ, CarBrowse.ACTION_SURPRISE,
                    CarBrowse.ACTION_SHUFFLE_ALL), quick.map { it.mediaId })
                assertTrue(quick.all { it.mediaMetadata.isPlayable == true })
                val picks = rows.drop(quick.size).takeWhile { group(it) == "Pick of the day" }
                assertTrue(picks.isNotEmpty() && picks.all { CarBrowse.isSelection(it.mediaId) })
                val singers = rows[quick.size + picks.size]
                assertEquals(CarBrowse.ACTION_SINGERS, singers.mediaId)
                assertEquals("Browse categories", group(singers))
                assertTrue(singers.mediaMetadata.isBrowsable == true)
                assertEquals(children(CarBrowse.TAB_ARTISTS).map { it.mediaId }, children(singers.mediaId).map { it.mediaId })
            } else {
                assertEquals(null, group(station))
            }
            assertEquals("My station", station.mediaMetadata.title.toString())
            assertTrue(station.mediaMetadata.isPlayable == true && station.mediaMetadata.isBrowsable == false)
            val resolved = on { browser.getItem(station.mediaId) }.get(10, TimeUnit.SECONDS).value!!
            assertEquals("My station", resolved.mediaMetadata.title.toString())
        }
        assertTrue(children(CarBrowse.RECENT_ROOT).single().mediaId in listOf("aa11", "bb22"))
    }

    @Test fun onlyVisiblePlaylistChangesReloadHomeAndReportItsActualSize() {
        on { browser.subscribe(CarBrowse.TAB_HOME, null) }.get(10, TimeUnit.SECONDS)
        assertEquals(Int.MAX_VALUE, homeChanges.poll(10, TimeUnit.SECONDS))
        val count = children(CarBrowse.TAB_HOME).size
        val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
        fun playlist(song: String) {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                prefs.edit().putString("playlists", """[{"id":"test","name":"Drive","songs":["$song"]}]""").apply()
            }
        }
        playlist("not-in-the-car")
        playlist("aa11")
        assertEquals(count + 1, homeChanges.poll(10, TimeUnit.SECONDS))
        assertEquals(count + 1, children(CarBrowse.TAB_HOME).size)
        assertTrue(homeChanges.isEmpty())
    }

    @Test fun savedHomeLayoutMovesSectionsAndCardsWithoutChangingRecentsOrPlaybackIds() {
        val store = carStore(context)
        val settings = JSONObject().put("radio_name", "Dorna Radio")
        store.setSite("", settings)
        val original = children(CarBrowse.TAB_HOME)
        val firstPick = original.first { CarBrowse.isSelection(it.mediaId) }
        val recent = children(CarBrowse.TAB_RECENTS).map { it.mediaId }
        val order = "quick: action:radio action:dj action:surprise action:shuffle:all picks: pick1 pick2 pick3 pick4 browse: action:singers again new spotlight videos audio playlists short quick long mix languages library".replace(
            "quick: action:radio action:dj action:surprise action:shuffle:all picks: pick1 pick2 pick3 pick4",
            "picks: pick1 pick2 pick3 pick4 action:singers quick: action:dj action:radio action:surprise action:shuffle:all"
        ).replace("browse: action:singers again new", "browse: library again new").removeSuffix(" library")
        store.setSite("", settings.put("car_home_layout", order))
        val home = children(CarBrowse.TAB_HOME)
        assertEquals(firstPick.mediaId, home.first().mediaId)
        assertEquals(listOf(CarBrowse.ACTION_SINGERS, CarBrowse.ACTION_DJ, CarBrowse.ACTION_RADIO,
            CarBrowse.ACTION_SURPRISE, CarBrowse.ACTION_SHUFFLE_ALL, CarBrowse.CATEGORY + "library"),
            home.dropWhile { CarBrowse.isSelection(it.mediaId) }.take(6).map { it.mediaId })
        assertEquals("Pick of the day", home.single { it.mediaId == CarBrowse.ACTION_SINGERS }
            .mediaMetadata.extras!!.getString(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_GROUP_TITLE))
        assertEquals(original.map { it.mediaId }.sorted(), home.map { it.mediaId }.sorted())
        assertEquals(recent, children(CarBrowse.TAB_RECENTS).map { it.mediaId })
    }

    @Test fun carArtKeepsPortraitHeadsAndLandscapeCentresWithoutStretchingTheOriginal() {
        val song = carStore(context).find("aa11")!!
        val portrait = File(song.dir, "thumb.jpg")
        val singer = File(context.filesDir, "car-cache/singers/${UUID.randomUUID()}.jpg")
        singer.parentFile!!.mkdirs()
        fun photo(file: File, w: Int, h: Int, start: Int) {
            val bitmap = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
            bitmap.eraseColor(Color.BLUE)
            bitmap.setPixels(IntArray(100 * 100) { Color.RED }, 0, 100, start, 0, 100, 100)
            file.outputStream().use { check(bitmap.compress(Bitmap.CompressFormat.JPEG, 100, it)) }
            bitmap.recycle()
        }
        try {
            photo(portrait, 100, 200, 0)
            photo(singer, 200, 100, 50)
            val originalPortrait = portrait.readBytes()
            val originalSinger = singer.readBytes()
            for (uri in listOf(CarArt.songUri(context, song), CarArt.singerUri(context, singer.name, "Singer"))) {
                val image = context.contentResolver.openInputStream(uri)!!.use { BitmapFactory.decodeStream(it) }!!
                assertEquals(image.width, image.height)
                for (p in listOf(image.width / 10, image.width * 9 / 10)) {
                    assertTrue(Color.red(image.getPixel(p, p)) > 200)
                }
                image.recycle()
            }
            assertArrayEquals(originalPortrait, portrait.readBytes())
            assertArrayEquals(originalSinger, singer.readBytes())
            photo(singer, 100, 100, 0)
            assertEquals(singer, CarCache.carPhoto(context, singer))
        } finally {
            singer.delete()
        }
    }

    @Test fun theCarListsPlaysAndShowsTheLyrics() {
        val rootResult = on { browser.getLibraryRoot(null) }.get(10, TimeUnit.SECONDS)
        val rootItem = rootResult.value!!
        val tabs = on { browser.getChildren(rootItem.mediaId, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        assertEquals(listOf("Home", "Recents", "Artists", "Library"), tabs.map { it.mediaMetadata.title.toString() })
        assertTrue(tabs.all { it.mediaMetadata.isBrowsable == true })

        val home = children(CarBrowse.TAB_HOME)
        assertTrue(home.first().mediaMetadata.isPlayable == true)
        val short = home.single { it.mediaMetadata.title.toString() == "Under 3 minutes" }
        assertTrue(short.mediaMetadata.isBrowsable == true)
        val quick = on { browser.getChildren(short.mediaId, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        assertEquals(setOf("aa11", "bb22"), quick.map { CarBrowse.songId(it.mediaId) }.toSet())

        val library = on { browser.getChildren(CarBrowse.TAB_LIBRARY, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        assertTrue(library.first().mediaId == CarBrowse.DOWNLOADED)
        val songs = library.filter { it.mediaMetadata.isPlayable == true }
        assertEquals(listOf("La Prueba", "Segunda"), songs.map { it.mediaMetadata.title.toString() })
        assertTrue(songs.all { it.mediaMetadata.isPlayable == true })

        val recentRoot = on { browser.getLibraryRoot(androidx.media3.session.MediaLibraryService.LibraryParams.Builder().setRecent(true).build()) }.get(10, TimeUnit.SECONDS).value!!
        val recentItems = on { browser.getChildren(recentRoot.mediaId, 0, 10, null) }.get(10, TimeUnit.SECONDS).value!!
        assertEquals(1, recentItems.size)

        // Android Auto plays a song by its id: the list plays from it on.
        on { browser.setMediaItem(MediaItem.Builder().setMediaId(quick.first().mediaId).build()); browser.prepare(); browser.play() }
        val titles = mutableSetOf<String>()
        var tracks = 0
        val until = System.currentTimeMillis() + 5000
        while (System.currentTimeMillis() < until) {
            on {
                titles += browser.mediaMetadata.title.toString()
                tracks = maxOf(tracks, browser.currentTracks.groups.count { it.type == C.TRACK_TYPE_AUDIO && it.isSelected })
            }
            Thread.sleep(100)
        }
        assertEquals(2, on { browser.mediaItemCount })
        assertTrue("the lyrics were the title: $titles", titles.containsAll(listOf("Primera linea", "Segunda linea")))
        assertEquals("the music and the voice play together", 2, tracks)
        assertTrue(on { browser.isPlaying && browser.currentPosition > 3000 })
        assertTrue("the picture is the lyrics card", on { browser.mediaMetadata.artworkData != null })

        // Singer louder: from 15% to 25%, and the button says so.
        val result = on { browser.sendCustomCommand(SessionCommand("singer.louder", Bundle.EMPTY), Bundle.EMPTY) }.get(10, TimeUnit.SECONDS)
        assertEquals(SessionResult.RESULT_SUCCESS, result.resultCode)
        Thread.sleep(300)
        assertTrue(on { browser.mediaButtonPreferences.map { it.displayName.toString() } }.contains("Singer louder (25%)"))
        assertEquals(25, context.getSharedPreferences("car", Context.MODE_PRIVATE).getInt("singer", -1))

        // "Play Segunda on Karaoke"
        on {
            browser.setMediaItem(MediaItem.Builder().setRequestMetadata(MediaItem.RequestMetadata.Builder().setSearchQuery("segunda").build()).build())
            browser.prepare()
        }
        Thread.sleep(500)
        assertEquals("bb22", on { browser.currentMediaItem?.mediaId })
    }

    private fun startRadio(shorten: Boolean = false, scheduled: Boolean = false, fade: Boolean = false,
                           preload: Int? = null, news: Boolean = false, autoResume: Boolean = false,
                           playFromDashboard: Boolean = false, opening: (() -> Unit)? = null) {
        val store = carStore(context)
        val site = "https://karaoke.example.com"
        store.setSite(site, JSONObject().put("skip_intro", false).put("radio_name", "Dorna Radio")
            .put("radio_talk_after", 0.2).put("radio_skip_intro", shorten).put("skip_intro_seconds", 1.0)
            .putOpt("radio_preload_seconds", preload).put("car_resume_radio", autoResume))
        if (shorten) for (song in store.songs()) {
            File(song.dir, "song.json").writeText(lyrics(Triple(4.0, 5.0, "First word")).toString())
        }
        // A sentence after each song, kept on the phone already (the website can't be reached here).
        radioFile.parentFile!!.mkdirs()
        assets.open("vocals.mp3").use { i -> radioFile.outputStream().use { i.copyTo(it) } }
        val radio = JSONObject("""{"on": true, "chime": null, "messages": [], "langs": {"en": {"ident": [], "hello": {}, "time": {},
            "sky": {}, "temp": {}, "next": []}}, "songs": {"aa11": {"lang": "en", "out": "${radioFile.name}"},
            "bb22": {"lang": "en", "out": "${radioFile.name}"}}}""")
        val listed = mutableListOf(Listed("aa11", "La Prueba", "Prueba", 6.0), Listed("bb22", "Segunda", "Prueba", 6.0))
        if (scheduled) {
            radio.put("schedule", org.json.JSONArray("""[{"hour":0,"part":"night","ids":["aa11","bb22"]}]"""))
            radio.getJSONObject("langs").getJSONObject("en").put("openings", JSONObject().put("night", radioFile.name))
            radio.getJSONObject("songs").put("cc33", radio.getJSONObject("songs").getJSONObject("aa11"))
            listed.add(Listed("cc33", "Outside this time slot", "Prueba", 6.0))
            check(store.dir("aa11").copyRecursively(store.dir("cc33"), overwrite = true))
            store.saved("cc33", "Outside this time slot", "Prueba", 6.0, emptyMap())
        }
        if (news) {
            val now = System.currentTimeMillis() / 1000
            radio.put("segments", org.json.JSONArray().put(JSONObject().put("id", now).put("what", "news")
                .put("start", now).put("end", now + 90).put("clip", radioFile.name)))
        }
        if (fade) radio.put("fades", JSONObject("""{"aa11":[1000,3500],"bb22":[1000,3500]}"""))
        val raw = JSONObject().put("songs", org.json.JSONArray(listed.map { it.toJson() })).put("radio", radio)
        store.setListed(site, "\"1\"", listed, raw.toString().toByteArray(),
            radio.optJSONArray("schedule"), radio.optJSONObject("fades"))

        val home = children(CarBrowse.TAB_HOME)
        val tile = home.first()
        assertEquals(CarBrowse.ACTION_RADIO, tile.mediaId)
        assertEquals(tile.mediaId, children(CarBrowse.TAB_RECENTS).first().mediaId)
        assertEquals("Dorna Radio", tile.mediaMetadata.title.toString())
        if (playFromDashboard) on { browser.play() }
        else on { browser.setMediaItem(MediaItem.Builder().setMediaId(tile.mediaId).build()); browser.prepare(); browser.play() }
        if (scheduled) {
            awaitPlayer("the time-specific opening was missing") { isPlaying && currentMediaItem?.mediaId == CarRadio.OPENING_ID }
            if (opening != null) opening() else on { browser.seekToNext() }
        }
        awaitPlayer("radio did not start") { isPlaying && currentMediaItem?.mediaId in listOf("aa11", "bb22") }
    }

    private fun awaitPlayer(message: String, ready: MediaBrowser.() -> Boolean) {
        val reached = CountDownLatch(1)
        val listener = object : Player.Listener {
            override fun onEvents(player: Player, events: Player.Events) {
                if (browser.ready()) reached.countDown()
            }
        }
        on { browser.addListener(listener); if (browser.ready()) reached.countDown() }
        try {
            assertTrue(message, reached.await(10, TimeUnit.SECONDS))
        } finally { on { browser.removeListener(listener) } }
    }

    @Test fun runningRadioPicksUpNewSongsFromTheNextSync() {
        // Keep the six-second fixture outside the advance preparation window:
        // the new song must first enter the queue on Next, not before the press.
        startRadio(shorten = true, scheduled = true, preload = 0)
        val store = carStore(context)
        val catalog = JSONObject(store.catalog()!!.readText())
        val station = catalog.getJSONObject("radio")
        val slots = station.getJSONArray("schedule")
        slots.getJSONObject(0).getJSONArray("ids").put("dd44")
        station.getJSONObject("songs").put("dd44", station.getJSONObject("songs").getJSONObject("aa11"))
        val listed = store.listed() + Listed("dd44", "New song", "New singer", 6.0)
        catalog.put("songs", org.json.JSONArray(listed.map { it.toJson() }))
        check(store.dir("aa11").copyRecursively(store.dir("dd44")))
        store.saved("dd44", "New song", "New singer", 6.0, emptyMap())
        store.setListed(store.site, "\"2\"", listed, catalog.toString().toByteArray(), slots)

        // The already selected song stays in place. No radio restart is needed.
        val next = on { browser.getMediaItemAt(browser.nextMediaItemIndex).mediaId }
        on { browser.seekToNext() }
        awaitPlayer("the new song was missing from the live radio queue") {
            isPlaying && currentMediaItem?.mediaId == next &&
                (currentMediaItemIndex + 1 until mediaItemCount).any { getMediaItemAt(it).mediaId == "dd44" }
        }
    }

    @Test fun firstSongAfterOpeningStartsAtCueWithoutPlayingZeroThenSeeking() {
        val transitions = LinkedBlockingQueue<Long>()
        val listener = object : Player.Listener {
            override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                if (item?.mediaId in listOf("aa11", "bb22")) transitions.add(browser.currentPosition)
            }
        }
        on { browser.addListener(listener) }
        try {
            startRadio(shorten = true, scheduled = true) { on { browser.seekTo(browser.duration - 500) } }
            assertEquals("song must be prepared with its cue before playback", 3000L, on {
                browser.currentTimeline.getWindow(browser.currentMediaItemIndex, Timeline.Window()).defaultPositionMs
            })
            val first = transitions.remove()
            assertTrue("first position after the presenter was $first ms", first in 3000L..3500L)
            assertTrue(on { browser.currentPosition >= 3000L })
        } finally { on { browser.removeListener(listener) } }
    }

    @Test fun autoResumeKeepsRadioPositionEvenAfterAnExplicitLibrarySelection() {
        startRadio(shorten = true, scheduled = true, autoResume = true)
        val stationSong = on { browser.currentMediaItem!!.mediaId }
        on { browser.seekTo(1100L); browser.pause() }
        awaitPlayer("station did not pause") { !playWhenReady && currentPosition in 1100L..1400L }
        val librarySong = MediaItem.Builder().setMediaId(CarBrowse.selection("short", "cc33")).build()
        on { browser.setMediaItem(librarySong); browser.prepare(); browser.play() }
        awaitPlayer("manual choice must win") {
            isPlaying && currentMediaItem?.mediaId == "cc33" && mediaButtonPreferences.none { it.displayName == "Dorna Radio: On" }
        }
        on { browser.pause(); browser.stop(); browser.clearMediaItems() }
        awaitPlayer("queue was not cleared") { currentMediaItem == null }
        assertEquals(CarBrowse.ACTION_RADIO, children(CarBrowse.RECENT_ROOT).single().mediaId)
        assertTrue("dashboard preview must stay silent", on { !browser.playWhenReady && browser.currentMediaItem == null })
        on { browser.play() }
        awaitPlayer("Play did not restore the radio song") {
            isPlaying && currentMediaItem?.mediaId == stationSong && mediaButtonPreferences.any { it.displayName == "Dorna Radio: On" }
        }
        assertTrue("a saved position before the intro cue must win", on { browser.currentPosition in 1100L..2100L })
    }

    @Test fun disabledRadioPreferenceResumesTheLastOrdinarySong() {
        startRadio(scheduled = true)
        val song = MediaItem.Builder().setMediaId(CarBrowse.selection("short", "cc33")).build()
        on { browser.setMediaItem(song); browser.prepare(); browser.play() }
        awaitPlayer("library song did not start") { isPlaying && currentMediaItem?.mediaId == "cc33" }
        on { browser.pause(); browser.stop(); browser.clearMediaItems() }
        awaitPlayer("queue was not cleared") { currentMediaItem == null }
        assertEquals("cc33", children(CarBrowse.RECENT_ROOT).single().mediaId)
        on { browser.play() }
        awaitPlayer("the radio replaced the user's last choice with the setting off") {
            isPlaying && currentMediaItem?.mediaId == "cc33" && mediaButtonPreferences.none { it.displayName == "Dorna Radio: On" }
        }
    }

    @Test fun disconnectDuringOpeningKeepsTheAnnouncedSongAndSkipsTheGreetingOnResume() {
        val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
        prefs.edit().putString("last_song", "cc33").putLong("last_pos_ms", 1500L).apply()
        startRadio(shorten = true, scheduled = true, autoResume = true, playFromDashboard = true) {
            val announced = on { browser.getMediaItemAt(1).mediaId }
            on { browser.pause(); browser.stop(); browser.clearMediaItems() }
            awaitPlayer("queue was not cleared") { currentMediaItem == null }
            on { browser.play() }
            awaitPlayer("expected the announced song") {
                isPlaying && currentMediaItem?.mediaId == announced && currentMediaItemIndex == 0
            }
            assertTrue(on { browser.currentPosition >= 3000L })
        }
    }

    @Test fun nextKeepsRadioAndResumesAfterSkippingThePresenter() {
        startRadio(shorten = true, scheduled = true)
        fun awaitSong(index: Int) {
            awaitPlayer("song $index did not play from its shortened intro") {
                currentMediaItemIndex == index && isPlaying && currentPosition >= 3000 &&
                    mediaMetadata.title.toString() != "● Dorna Radio"
            }
            assertTrue(on { browser.mediaButtonPreferences.any { it.displayName == "Dorna Radio: On" } })
            // After the opening and this period's two songs.
            assertEquals(3, on { (0 until browser.mediaItemCount).first { browser.getMediaItemAt(it).mediaId == "cc33" } })
        }
        fun awaitPresenter(index: Int) {
            awaitPlayer("no presenter at the end of song $index") {
                currentMediaItemIndex == index && mediaMetadata.title.toString() == "● Dorna Radio" && playWhenReady
            }
        }
        awaitSong(1)
        on { browser.seekToNext() }
        awaitSong(2)
        on { browser.seekToNextMediaItem() }
        awaitSong(3)
        assertEquals(0, context.getSharedPreferences("car", Context.MODE_PRIVATE).getInt("radio_breaks", -1))
        awaitPresenter(3)
        on { browser.seekToNext() }
        awaitSong(4)
        awaitPresenter(4)
    }

    @Test fun pausedControllerReselectsNextQueueIdAndThePresenterReturns() {
        startRadio(shorten = true, scheduled = true)
        val next = on { browser.getMediaItemAt(browser.nextMediaItemIndex).mediaId }
        on {
            browser.pause()
            browser.setMediaItem(MediaItem.Builder().setMediaId(next).build())
            browser.prepare()
            browser.play()
        }
        awaitPlayer("controller lost the station queue") {
            isPlaying && currentMediaItem?.mediaId == next && hasNextMediaItem() &&
                mediaButtonPreferences.any { it.displayName == "Dorna Radio: On" }
        }
        awaitPlayer("presenter missing after controller reselected the next item") {
            currentMediaItem?.mediaId == next && mediaMetadata.title.toString() == "● Dorna Radio"
        }
    }

    @Test fun playsBulletinOnceAndReturnsToNormalPresenter() {
        startRadio(fade = true, news = true)
        awaitPlayer("news missing after fade") {
            mediaMetadata.title.toString() == "● خبرهای جورجیا" && playWhenReady
        }
        assertTrue(on { browser.currentPosition >= 3450L })
        on { browser.seekToNext() }
        awaitPlayer("ordinary presenter did not return") {
            mediaMetadata.title.toString() == "● Dorna Radio" && playWhenReady
        }
    }

    @Test fun fadesBothStemsThenSpeaksAndRestoresTheNextSong() {
        startRadio(fade = true)
        val first = on { browser.currentMediaItemIndex }
        awaitPlayer("no gradual fade") { isPlaying && volume in 0.25f..0.75f }
        awaitPlayer("presenter did not follow the edit") {
            mediaMetadata.title.toString() == "● Dorna Radio" && playWhenReady
        }
        assertTrue(on { browser.currentPosition in 3450L..4000L && browser.volume == 0f })
        on { browser.seekToNext() }
        awaitPlayer("Next kept the previous volume") {
            currentMediaItemIndex == first + 1 && isPlaying && volume == 1f
        }
        awaitPlayer("no fade on the next song") { isPlaying && volume in 0.25f..0.75f }
        val result = on { browser.sendCustomCommand(SessionCommand("car.dj", Bundle.EMPTY), Bundle.EMPTY) }
        assertEquals(SessionResult.RESULT_SUCCESS, result.get(10, TimeUnit.SECONDS).resultCode)
        awaitPlayer("leaving radio must cancel the fade") { isPlaying && volume == 1f }
    }

    /** Even with an early last lyric and a legacy delay, wait for all six seconds. */
    @Test fun theRadioSpeaksBetweenTheSongs() {
        startRadio()
        val first = on { browser.currentMediaItem?.mediaId }
        assertTrue(on { browser.mediaButtonPreferences.map { it.displayName.toString() } }.contains("Dorna Radio: On"))
        val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
        assertEquals("the singer as recorded on the radio", 100, (on { browser.mediaButtonPreferences }
            .first { it.displayName.toString().startsWith("Singer louder") }.displayName.toString().filter(Char::isDigit)).toInt())
        var onAir = false
        val until = System.currentTimeMillis() + 20000
        while (System.currentTimeMillis() < until && on { browser.currentMediaItem?.mediaId } == first) {
            on {
                if (browser.mediaMetadata.title.toString() == "● Dorna Radio") {
                    onAir = true
                    assertTrue("presenter cut off the song", browser.currentPosition >= 5900)
                    assertTrue("the presenter is shown playing", browser.playWhenReady)
                }
            }
            Thread.sleep(100)
        }
        assertTrue("the presenter was on the car's screen", onAir)
        assertTrue("then the next song", on { browser.currentMediaItem?.mediaId } != first)
        Thread.sleep(500)
        assertTrue(on { browser.isPlaying })
        assertEquals(1, prefs.getInt("radio_breaks", -1))

        // Tapping a recent song that's also in the station queue leaves radio.
        val picked = children(CarBrowse.TAB_RECENTS).single { CarBrowse.songId(it.mediaId) == first }
        on { browser.setMediaItem(MediaItem.Builder().setMediaId(picked.mediaId).build()); browser.prepare() }
        awaitPlayer("a Recents song was mistaken for radio queue navigation") {
            currentMediaItem?.mediaId == first && mediaButtonPreferences.none { it.displayName == "Dorna Radio: On" }
        }
    }
}
