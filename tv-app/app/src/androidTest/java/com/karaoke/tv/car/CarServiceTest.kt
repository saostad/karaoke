package com.karaoke.tv.car

import android.content.ComponentName
import android.content.Context
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.session.MediaBrowser
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import androidx.media3.session.SessionToken
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.util.concurrent.Callable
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
        on { browser.stop(); browser.clearMediaItems(); browser.release() }
        thread.quitSafely()
        root.deleteRecursively()
        context.getSharedPreferences("car", Context.MODE_PRIVATE).edit().clear().commit()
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

    /** Dorna Radio: over a song's end the presenter speaks (on the car's screen too), goes on
     *  after it has ended, and then the next song starts. */
    @Test fun theRadioSpeaksBetweenTheSongs() {
        val store = Store(root)
        val site = "https://karaoke.example.com"
        store.setSite(site, JSONObject().put("skip_intro", false).put("radio_name", "Dorna Radio").put("radio_talk_after", 0.2))
        // A sentence after each song, kept on the phone already (the website can't be reached here).
        val clips = File(context.cacheDir, "radio").apply { mkdirs() }
        for (name in listOf("0000000000000a11.mp3", "0000000000000b22.mp3")) assets.open("vocals.mp3").use { i -> File(clips, name).outputStream().use { i.copyTo(it) } }
        val radio = JSONObject("""{"on": true, "chime": null, "messages": [], "langs": {"en": {"ident": [], "hello": {}, "time": {},
            "sky": {}, "temp": {}, "next": []}}, "songs": {"aa11": {"lang": "en", "out": "0000000000000a11.mp3"},
            "bb22": {"lang": "en", "out": "0000000000000b22.mp3"}}}""")
        val listed = listOf(Listed("aa11", "La Prueba", "Prueba", 6.0), Listed("bb22", "Segunda", "Prueba", 6.0))
        store.setListed(site, "\"1\"", listed, JSONObject().put("songs", org.json.JSONArray(listed.map { it.toJson() })).put("radio", radio).toString().toByteArray())

        val home = on { browser.getChildren(CarBrowse.TAB_HOME, 0, 100, null) }.get(10, TimeUnit.SECONDS).value!!
        val tile = home.single { it.mediaId == CarBrowse.ACTION_RADIO }
        assertEquals("Dorna Radio", tile.mediaMetadata.title.toString())
        on { browser.setMediaItem(MediaItem.Builder().setMediaId(CarBrowse.ACTION_RADIO).build()); browser.prepare(); browser.play() }
        Thread.sleep(500)
        val first = on { browser.currentMediaItem?.mediaId }
        assertTrue(on { browser.mediaButtonPreferences.map { it.displayName.toString() } }.contains("Dorna Radio: On"))
        val prefs = context.getSharedPreferences("car", Context.MODE_PRIVATE)
        assertEquals("the singer as recorded on the radio", 100, (on { browser.mediaButtonPreferences }
            .first { it.displayName.toString().startsWith("Singer louder") }.displayName.toString().filter(Char::isDigit)).toInt())
        var onAir = false
        var afterTheSong = false
        val until = System.currentTimeMillis() + 20000
        while (System.currentTimeMillis() < until && on { browser.currentMediaItem?.mediaId } == first) {
            on {
                if (browser.mediaMetadata.title.toString() == "● Dorna Radio") {
                    onAir = true
                    // The song is over, the presenter isn't: the car shows it playing.
                    if (browser.currentPosition >= 5900 && browser.playWhenReady) afterTheSong = true
                }
            }
            Thread.sleep(100)
        }
        assertTrue("the presenter was on the car's screen", onAir)
        assertTrue("she went on after the song, shown playing", afterTheSong)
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
