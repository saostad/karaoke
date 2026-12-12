package com.karaoke.tv.car

import java.io.File
import java.io.IOException
import java.nio.file.Files
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/** Songs come from the website onto the phone and stay up to date (Sync, Store). */
class SyncTest {
    private val root: File = Files.createTempDirectory("car").toFile()
    @After fun cleanUp() { root.deleteRecursively() }

    /** The web player's Worker: files with ETags; If-None-Match on an unchanged file is 304. */
    private class FakeSite : Web {
        val files = mutableMapOf<String, String>()
        val asked = mutableListOf<String>()
        var breakAt: String? = null
        override fun get(url: String, etag: String?, body: (java.io.InputStream) -> Unit): Fetched {
            val path = url.removePrefix(SITE)
            asked += "$path ${etag ?: "-"}"
            val text = files[path] ?: return Fetched(404, null)
            val tag = "\"${text.hashCode()}\""
            if (etag == tag) return Fetched(304, tag)
            if (path == breakAt) {
                body("partial".byteInputStream())
                throw IOException("connection reset")
            }
            body(text.byteInputStream())
            return Fetched(200, tag)
        }
    }

    private val site = FakeSite().apply {
        files["/catalog.json"] = """{"songs": [{"id": "ab12", "title": "La Bamba", "artist": "Ritchie Valens", "duration": 126.9},
            {"id": "cd34", "title": "Pol", "artist": "Googoosh", "duration": 342}], "settings": {"lead_in_seconds": 0.5}}"""
        for (id in listOf("ab12", "cd34")) {
            files["/songs/$id.json"] = """{"id": "$id"}"""
            files["/media/$id/instrumental.mp3"] = "music $id"
            files["/media/$id/vocals.mp3"] = "voice $id"
        }
        files["/media/ab12/thumb.jpg"] = "picture"
    }
    private val store = Store(root)
    private val sync = Sync(store, site)
    private fun song(catalog: JSONObject, id: String) =
        (0 until catalog.getJSONArray("songs").length()).map { catalog.getJSONArray("songs").getJSONObject(it) }.first { it.getString("id") == id }

    @Test fun aSongIsKeptWithItsFilesAndOnlyChangesComeAgain() {
        val catalog = sync.catalog(SITE)
        assertTrue(sync.keep(SITE, song(catalog, "ab12")))
        val kept = store.song("ab12")!!
        assertEquals("music ab12", kept.instrumental.readText())
        assertEquals("picture", kept.thumb!!.readText())
        assertEquals(0.5, store.rules.leadIn, 0.0)
        assertEquals(SITE, store.site)

        site.asked.clear()
        assertFalse(sync.keep(SITE, song(catalog, "ab12"))) // nothing changed
        assertTrue(site.asked.all { !it.endsWith(" -") }) // each asked with its ETag

        site.files["/songs/ab12.json"] = """{"id": "ab12", "offset_ms": 300}"""
        site.files.remove("/media/ab12/thumb.jpg")
        assertTrue(sync.keep(SITE, song(catalog, "ab12")))
        assertEquals("""{"id": "ab12", "offset_ms": 300}""", kept.song.readText())
        assertNull(store.song("ab12")!!.thumb)
        assertNull(store.song("cd34")) // only the songs picked
    }

    @Test fun aBrokenDownloadLeavesNoHalfSong() {
        val catalog = sync.catalog(SITE)
        site.breakAt = "/media/cd34/vocals.mp3"
        try { sync.keep(SITE, song(catalog, "cd34")); fail() } catch (e: CarError) {
            assertEquals("“Pol” was not downloaded: the connection broke. Try again.", e.message)
        }
        assertNull(store.song("cd34"))
        assertFalse(store.dir("cd34").exists())

        sync.keep(SITE, song(catalog, "ab12"))
        site.files["/media/ab12/vocals.mp3"] = "voice ab12, fixed"
        site.breakAt = "/media/ab12/vocals.mp3"
        try { sync.keep(SITE, song(catalog, "ab12")); fail() } catch (_: CarError) {}
        assertEquals("voice ab12", store.song("ab12")!!.vocals.readText()) // the old one still plays
        assertTrue(store.dir("ab12").listFiles()!!.none { it.name.endsWith(".part") })
    }

    @Test fun songsTakenOffTheWebsiteStayButAreMarked() {
        val catalog = sync.catalog(SITE)
        sync.keep(SITE, song(catalog, "ab12"))
        site.files["/catalog.json"] = """{"songs": []}"""
        sync.catalog(SITE)
        assertTrue(store.song("ab12")!!.gone)
        assertTrue(store.song("ab12")!!.instrumental.isFile)
        store.remove("ab12")
        assertTrue(store.songs().isEmpty())
        assertFalse(store.dir("ab12").exists())
    }

    @Test fun websiteProblemsAreExplained() {
        site.files.remove("/catalog.json")
        try { sync.catalog(SITE); fail() } catch (e: CarError) { assertTrue(e.message!!.contains("has no songs yet")) }
        site.files["/catalog.json"] = "<html>"
        try { sync.catalog(SITE); fail() } catch (e: CarError) { assertEquals("karaoke.example.com is not a Karaoke web player.", e.message) }
        val offline = Sync(store) { _, _, _ -> throw IOException("no network") }
        try { offline.catalog(SITE); fail() } catch (e: CarError) { assertTrue(e.message!!.startsWith("Can't reach karaoke.example.com")) }
    }

    private companion object { const val SITE = "https://karaoke.example.com" }
}
