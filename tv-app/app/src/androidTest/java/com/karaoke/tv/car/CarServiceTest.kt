package com.karaoke.tv.car

import android.content.ComponentName
import android.content.Context
import android.icu.util.Calendar
import android.icu.util.ULocale
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.session.MediaBrowser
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
import java.util.concurrent.TimeUnit
import org.json.JSONObject
import org.junit.After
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
    private val radioFile = File(context.cacheDir, "radio/${UUID.randomUUID().toString().replace("-", "").take(16)}.mp3")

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
        store.setSite("https://karaoke.example.com", JSONObject().put("skip_intro", false).put("lead_in_seconds", 0.1))
        for ((id, title) in listOf("aa11" to "La Prueba", "bb22" to "Segunda")) {
            val dir = store.dir(id).apply { mkdirs() }
            for (f in listOf("instrumental.mp3", "vocals.mp3")) assets.open(f).use { i -> File(dir, f).outputStream().use { i.copyTo(it) } }
            File(dir, "song.json").writeText(lyrics(Triple(0.3, 1.8, "Primera linea"), Triple(2.4, 4.0, "Segunda linea")).toString())
            store.saved(id, title, "Prueba", 6.0, mapOf("song.json" to "\"1\""))
        }
        val token = SessionToken(context, ComponentName(context, CarService::class.java))
        browser = on { MediaBrowser.Builder(context, token).setApplicationLooper(thread.looper).buildAsync() }.get(10, TimeUnit.SECONDS)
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
            root.deleteRecursively()
            context.getSharedPreferences("car", Context.MODE_PRIVATE).edit().clear().commit()
        }
    }

    @Test fun theCarListsPlaysAndShowsTheLyrics() {
        val rootResult = on { browser.getLibraryRoot(null) }.get(10, TimeUnit.SECONDS)
        val rootItem = rootResult.value!!
        val tabs = on { browser.getChildren(rootItem.mediaId, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        assertEquals(listOf("Home", "Recents", "Artists", "Library"), tabs.map { it.mediaMetadata.title.toString() })
        assertTrue(tabs.all { it.mediaMetadata.isBrowsable == true })

        val home = on { browser.getChildren(CarBrowse.TAB_HOME, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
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
                           preload: Int? = null, news: Boolean = false) {
        val store = carStore(context)
        val site = "https://karaoke.example.com"
        store.setSite(site, JSONObject().put("skip_intro", false).put("radio_name", "Dorna Radio")
            .put("radio_talk_after", 0.2).put("radio_skip_intro", shorten).put("skip_intro_seconds", 1.0)
            .putOpt("radio_preload_seconds", preload))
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

        val home = on { browser.getChildren(CarBrowse.TAB_HOME, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        val tile = home.single { it.mediaId == CarBrowse.ACTION_RADIO }
        assertEquals("Dorna Radio", tile.mediaMetadata.title.toString())
        on { browser.setMediaItem(MediaItem.Builder().setMediaId(CarBrowse.ACTION_RADIO).build()); browser.prepare(); browser.play() }
        if (scheduled) {
            awaitPlayer("the time-specific opening was missing") { isPlaying && currentMediaItem?.mediaId == CarRadio.OPENING_ID }
            on { browser.seekToNext() }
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

        // Another pick: the songs go on without the presenter.
        on { browser.setMediaItem(MediaItem.Builder().setMediaId("aa11").build()); browser.prepare() }
        Thread.sleep(500)
        assertTrue(on { browser.mediaButtonPreferences.map { it.displayName.toString() } }.none { it.endsWith(": On") && it.startsWith("Dorna") })
    }
}

@RunWith(AndroidJUnit4::class)
class RadioCalendarTest {
    @Test fun usesLocalPersianDaysAndTheEveOfTheLastWednesday() {
        val date = Calendar.getInstance(ULocale("fa_IR@calendar=persian"))
        fun on(year: Int, month: Int, day: Int): String? {
            date.time = java.util.GregorianCalendar(year, month - 1, day, 0, 1).time
            return CarRadio.iranianOccasion(date)
        }
        assertEquals(null, on(2026, 12, 20))
        assertEquals("yalda", on(2026, 12, 21))
        assertEquals(null, on(2026, 12, 22))
        assertEquals("nowruz", on(2027, 3, 21))
        assertEquals("sizdah", on(2027, 4, 2))
        assertEquals("suri", on(2027, 3, 16))
        assertEquals("suri", on(2024, 3, 12))
        assertEquals(null, on(2024, 3, 19)) // Nowruz itself is Wednesday
        assertEquals("suri", on(2025, 3, 18))
    }
}
