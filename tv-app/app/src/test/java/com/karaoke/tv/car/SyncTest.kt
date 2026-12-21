package com.karaoke.tv.car

import java.io.File
import java.io.IOException
import java.nio.file.Files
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
    private fun song(catalog: List<Listed>, id: String) = catalog.first { it.id == id }

    @Test fun phoneUpgradesTheCarListOnceAndKeepsTheLastCompleteCatalogOffline() {
        val original = site.files.getValue("/catalog.json")
        store.setSite(SITE, null)
        store.setListed(SITE, "\"${original.hashCode()}\"", listOf(Listed("ab12", "La Bamba", "", 127.0)))
        assertNull(store.catalog())
        assertTrue(sync.refresh(SITE, forPhone = true))
        assertEquals("/catalog.json -", site.asked.single())
        val restored = Store(root)
        assertEquals(original, restored.catalog()!!.readText())
        assertEquals(0L, restored.bytes())
        assertFalse(Sync(restored, site).refresh(SITE, forPhone = true))
        assertEquals("/catalog.json ${restored.listedEtag(SITE)}", site.asked.last())

        site.files["/catalog.json"] = """{"songs":[]}"""
        site.breakAt = "/catalog.json"
        try {
            sync.refresh(SITE, forPhone = true)
            fail("The interrupted transfer should fail")
        } catch (_: CarError) {}
        assertEquals(original, Store(root).catalog()!!.readText())
        val stale = store.catalog()!!
        site.breakAt = null
        assertTrue(sync.refresh(SITE, forPhone = true))
        assertFalse(stale.exists())
        assertTrue(store.library().isEmpty())
        assertEquals(site.files["/catalog.json"], Store(root).catalog()!!.readText())
        store.setSite("https://new.example", null)
        assertNull(store.catalog())
        assertFalse(sync.refresh(SITE, forPhone = true))
        assertEquals("https://new.example", store.site)
    }

    @Test fun carUsesTheSameSlotsSongsAndGreetingsAsTheOtherPlayers() {
        val fixture = org.json.JSONObject(File("../../tests/radio_schedule.json").readText())
        val slots = fixture.getJSONArray("schedule")
        val greetings = org.json.JSONObject()
        for (i in 0 until slots.length()) {
            val part = slots.getJSONObject(i).getString("part")
            greetings.put(part, part)
        }
        val radio = org.json.JSONObject("""{"on":true,"langs":{"fa":{"openings":$greetings,"hello":$greetings}}}""")
            .put("schedule", slots)
            .put("fades", org.json.JSONObject("""{"1":[183000,187000]}"""))
        val listed = (0 until 12).map { org.json.JSONObject().put("id", it.toString()) }
        site.files["/catalog.json"] = org.json.JSONObject().put("songs", org.json.JSONArray(listed))
            .put("radio", radio).toString()
        assertTrue(sync.refresh(SITE))
        val saved = Store(root)
        val schedule = saved.radioSchedule()
        val fade = saved.radioFade("1")!!
        assertNull(saved.radioFade("2"))
        assertEquals(listOf(1f, 1f, .84375f, .5f, .15625f, 0f, 0f),
            (182L..188L).map { fade.gain(it * 1000) })
        val station = RadioManifest.from(radio)
        val hours = fixture.getJSONArray("hours")
        for (i in 0 until hours.length()) {
            val hour = hours.getInt(i)
            val slot = RadioSlot.at(schedule, hour)!!
            val expected = slots.getJSONObject(fixture.getJSONArray("expected").getInt(i))
            val part = expected.getString("part")
            assertEquals(part, station.opening("a", slot.part))
            assertEquals(expected.getJSONArray("ids").toString(),
                org.json.JSONArray(slot.pool(saved.library()).map { it.id }).toString())
            assertEquals(listOf(part), RadioPlan.clips(1, "a", null, station, RadioRules(), hour, 0,
                opened = true, part = slot.part, newSlot = true).map { it.clip })
        }
    }

    @Test fun carRestoresMissingRadioCatalogEvenWhenTheSongListIsUnchanged() {
        site.files["/catalog.json"] = """{"songs":[],"radio":{"on":true,"langs":{"fa":{"next":["intro"]}}}}"""
        assertTrue(sync.refresh(SITE))
        assertTrue(store.catalog()!!.delete())
        assertTrue(sync.refresh(SITE))
        assertEquals("/catalog.json -", site.asked.last())
        assertEquals(site.files["/catalog.json"], store.catalog()!!.readText())
        assertFalse(sync.refresh(SITE))
    }

    @Test fun aMissingArtistDoesNotBecomeAnArtistNamedNullOnDownloadedSongs() {
        store.saved("ab12", "Song", "null", 60.0, emptyMap())
        site.files["/catalog.json"] = """{"songs":[{"id":"ab12","title":"Song","artist":null}]}"""
        sync.refresh(SITE)
        assertEquals("", store.library().single().artist)
    }

    @Test fun downloadedSongsKeepTheirCategoriesWhenRemovedFromTheSite() {
        site.files["/catalog.json"] = """{"songs":[{"id":"ab12","language":"es","source_video":true}],
            "languages":[{"code":"es","name":"Spanish"}]}"""
        sync.keep(SITE, sync.catalog(SITE).single())
        site.files["/catalog.json"] = """{"songs":[]}"""
        sync.refresh(SITE)
        val song = Store(root).library().single()
        assertTrue(song.gone && song.video)
        assertEquals("Spanish", song.language)
    }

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
        val offline = Sync(store, Web { _, _, _ -> throw IOException("no network") })
        try { offline.catalog(SITE); fail() } catch (e: CarError) { assertTrue(e.message!!.startsWith("Can't reach karaoke.example.com")) }
    }

    /** A website that lists each file's MD5 (= its ETag there), as karaoke/web.py does now. */
    private fun withMd5() {
        fun tag(path: String) = site.files[path]!!.hashCode().toString()
        site.files["/catalog.json"] = """{"songs": [
            {"id": "ab12", "title": "La Bamba", "artist": "Ritchie Valens", "duration": 126.9,
             "md5": {"song.json": "${tag("/songs/ab12.json")}", "instrumental.mp3": "${tag("/media/ab12/instrumental.mp3")}",
                     "vocals.mp3": "${tag("/media/ab12/vocals.mp3")}", "thumb.jpg": "${tag("/media/ab12/thumb.jpg")}"}},
            {"id": "cd34", "title": "Pol", "artist": "Googoosh", "duration": 342,
             "md5": {"song.json": "${tag("/songs/cd34.json")}", "instrumental.mp3": "${tag("/media/cd34/instrumental.mp3")}",
                     "vocals.mp3": "${tag("/media/cd34/vocals.mp3")}"}}]}"""
    }

    @Test fun theSongListIsAskedAgainOnlyIfItChanged() {
        assertTrue(sync.refresh(SITE))
        assertEquals(listOf("ab12", "cd34"), store.listed().map { it.id })
        site.asked.clear()
        assertFalse(sync.refresh(SITE)) // "not modified"
        assertEquals(listOf("/catalog.json \"${site.files["/catalog.json"]!!.hashCode()}\""), site.asked)
        site.files["/catalog.json"] = """{"songs": [{"id": "ef56", "title": "New", "artist": "Someone", "duration": 60}]}"""
        assertTrue(sync.refresh(SITE))
        assertEquals(listOf("ef56"), store.listed().map { it.id })
        assertEquals(emptyList<Listed>(), store.listed("https://other.example.com")) // another website's list isn't shown
    }

    @Test fun theCarListsEveryWebsiteSongAndTheDownloadedOnesNoLongerThere() {
        sync.keep(SITE, song(sync.catalog(SITE), "cd34"))
        site.files["/catalog.json"] = """{"songs": [{"id": "ab12", "title": "La Bamba", "artist": "Ritchie Valens", "duration": 126.9}]}"""
        sync.refresh(SITE)
        val all = store.library()
        assertEquals(listOf("ab12", "cd34"), all.map { it.id })
        assertFalse(all[0].pinned) // streams
        assertTrue(all[1].pinned && all[1].gone) // downloaded, no longer on the website: still plays
        assertEquals("Pol", store.find("cd34")!!.title)
        assertNull(store.find("zz99"))
    }

    @Test fun withTheWebsitesMd5sAnUnchangedSongCostsNoRequest() {
        withMd5()
        val catalog = sync.catalog(SITE)
        assertTrue(sync.keep(SITE, song(catalog, "cd34")))
        assertTrue(site.asked.none { it.startsWith("/media/cd34/thumb.jpg") }) // listed without a picture: not asked
        site.asked.clear()
        assertFalse(sync.keep(SITE, song(catalog, "cd34")))
        assertEquals(emptyList<String>(), site.asked)
        assertEquals("cd34", store.library().first { it.pinned }.id)
        assertEquals(site.files["/media/cd34/vocals.mp3"]!!.hashCode().toString(), store.find("cd34")!!.md5["vocals.mp3"])
    }

    @Test fun aSongPlayedBeforeIsDownloadedFromTheCacheNotTheWebsite() {
        withMd5()
        val copied = mutableListOf<String>()
        val fromCache = Sync(store, site) { id, name, md5, to ->
            if (name != "instrumental.mp3" && name != "vocals.mp3") return@Sync false
            assertEquals(site.files["/media/$id/$name"]!!.hashCode().toString(), md5)
            to.writeText("cached $name"); copied += name; true
        }
        val catalog = fromCache.catalog(SITE)
        site.asked.clear()
        fromCache.keep(SITE, song(catalog, "ab12"))
        assertEquals(listOf("instrumental.mp3", "vocals.mp3"), copied)
        assertTrue(site.asked.none { it.contains(".mp3") })
        assertEquals("cached vocals.mp3", store.song("ab12")!!.vocals.readText())
        site.asked.clear()
        assertFalse(fromCache.keep(SITE, song(catalog, "ab12"))) // and it counts as up to date
        assertEquals(emptyList<String>(), site.asked)
    }

    @Test fun etagsMatchTheirMd5() {
        assertTrue(Sync.sameFile("\"c9d10ff835000f8d6c0c24de737e4092\"", "c9d10ff835000f8d6c0c24de737e4092"))
        assertTrue(Sync.sameFile("W/\"ABC\"", "abc"))
        assertFalse(Sync.sameFile("\"abc\"", "abd"))
    }

    @Test fun singerPictureAndMoodArePersistedValidatedAndUpgradeFromOlderCache() {
        site.files["/catalog.json"] = """{"songs":[
            {"id":"ab12","title":"Man Amadeam","artist":"Googoosh","duration":200,
             "singer_picture":"/singers/032e0f48cb46-a3a960.jpg",
             "mood":{"e":74,"b":82,"p":19,"h":70,"v":85,"t":82,"r":33}},
            {"id":"cd34","title":"Bad Path","artist":"Test","duration":100,"singer_picture":"/../etc/passwd"}]}"""
        // Simulate an older version-3 library.json on disk: listedEtag returns null so it re-fetches once.
        File(root, "library.json").writeText("""{"version":3,"site":"$SITE","etag":"\"old\"","songs":[]}""")
        store.setSite(SITE, null)
        assertNull(Store(root).listedEtag(SITE))

        assertTrue(sync.refresh(SITE))
        val restored = Store(root).library().associateBy { it.id }
        assertEquals("/singers/032e0f48cb46-a3a960.jpg", restored.getValue("ab12").singerPicture)
        assertEquals(Mood(74, 82, 19, 70, 85, 82, 33), restored.getValue("ab12").mood)
        assertEquals("", restored.getValue("cd34").singerPicture)
        assertEquals(null, restored.getValue("cd34").mood)
    }

    private companion object { const val SITE = "https://karaoke.example.com" }
}
