package com.karaoke.tv.car

import java.io.File
import java.nio.file.Files
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Android Auto tabs, artwork-grid ordering, artist grouping, and startup resumption. */
class CarBrowseTest {
    private val root: File = Files.createTempDirectory("car-browse").toFile()
    @After fun cleanUp() { root.deleteRecursively() }

    private fun song(id: String, title: String, artist: String, duration: Double = 180.0, savedAt: Long = 0L) =
        Kept(id, title, artist, duration, gone = false, dir = File(root, id), savedAt = savedAt)

    @Test fun storePreservesCatalogOrderNewestFirst() {
        val store = Store(root)
        // Catalog lists newest first: "Zebra" before "Alpha"
        store.setSite("https://karaoke.example.com", null, listOf("s3", "s1", "s2"))
        store.saved("s2", "Alpha", "Artist A", 120.0, mapOf("song.json" to "\"1\""))
        store.saved("s1", "Middle", "Artist B", 120.0, mapOf("song.json" to "\"1\""))
        store.saved("s3", "Zebra", "Artist A", 120.0, mapOf("song.json" to "\"1\""))
        assertEquals(listOf("s3", "s1", "s2"), store.songs().map { it.id })
    }

    @Test fun homeMatchesWebAndKeepsFolderOrderWhenSelectingASong() {
        val fixture = JSONObject(File("../../tests/home_rows.json").readText())
        val store = Store(root)
        store.setSite("https://karaoke.example.com", null)
        store.setListed(store.site, "tag", Sync.listedOf(fixture))
        val songs = Store(root).library()
        val recent = fixture.getJSONArray("recent")
        val rows = CarBrowse.categories(songs, (0 until recent.length()).map { recent.getString(it) },
            fixture.getJSONArray("playlists").toString(), fixture.getInt("day"))
        val expected = fixture.getJSONArray("expected")
        assertEquals(expected.length(), rows.size)
        rows.forEachIndexed { i, row ->
            val want = expected.getJSONArray(i)
            assertEquals(want.getString(0), row.key)
            assertEquals(want.getString(1), row.title)
            assertEquals(want.getString(2), row.songs.joinToString("") { it.id })
            val selection = CarBrowse.selection(row.key, row.songs.last().id)
            assertEquals(row.songs.last().id, CarBrowse.songId(selection))
            assertEquals(row.songs, CarBrowse.queue(selection, rows))
        }
        assertNull(CarBrowse.queue(CarBrowse.selection("long", "f"), rows))
        assertEquals(emptyList<Any>(), CarBrowse.categories(emptyList(), emptyList(), null, 0))
    }

    @Test fun recentsArtistsAndLibraryOrderCorrectly() {
        val songs = listOf(
            song("s3", "Zebra", "Mahasti"),
            song("s2", "Bia", "mahasti"),
            song("s1", "Aadat", "Siavash"),
            song("s4", "Mystery", ""),
        )
        // Recents falls back to newest-first when empty, otherwise MRU
        assertEquals(listOf("s3", "s2", "s1", "s4"), CarBrowse.recents(songs, emptyList()).map { it.id })
        assertEquals(listOf("s1", "s3"), CarBrowse.recents(songs, listOf("s1", "missing", "s3")).map { it.id })

        // Artists grouped case-insensitively, ordered by song count desc
        val artists = CarBrowse.artists(songs)
        assertEquals(listOf("Mahasti", "Siavash", "Unknown artist"), artists.map { it.name })
        assertEquals(listOf("s3", "s2"), CarBrowse.artistSongs(songs, artists[0].id).map { it.id })

        // Library tab is A-Z
        assertEquals(listOf("Aadat", "Bia", "Mystery", "Zebra"), CarBrowse.libraryAlphabetical(songs).map { it.title })
    }

    @Test fun recentHistoryDeduplicatesAndCaps() {
        var ids = CarBrowse.parseRecents("s1, s2, s1")
        assertEquals(listOf("s1", "s2"), ids)
        ids = CarBrowse.recordRecent(ids, "s2")
        assertEquals(listOf("s2", "s1"), ids)
        assertEquals("s2,s1", CarBrowse.serializeRecents(ids))
    }

    @Test fun queueNavigationKeepsRadioButExplicitSelectionsDoNot() {
        val queue = listOf("one", "two", "three")
        fun target(id: String, search: Boolean = false) =
            CarBrowse.radioTarget(queue, listOf(id), 0, search)
        assertEquals(1, target("two"))
        assertEquals(2, CarBrowse.radioTarget(queue, queue, 2, false))
        assertNull(target(CarBrowse.selection("picks", "two")))
        assertNull(target("two", true))
        assertNull(target(CarBrowse.ACTION_DJ))
        assertNull(target("outside"))
        assertNull(CarBrowse.radioTarget(queue, listOf("two", "outside"), 0, false))
        assertNull(CarBrowse.radioTarget(queue, emptyList(), 0, false))
    }

    @Test fun resumePlanRestoresLastSongAndResetsNearEnd() {
        val songs = listOf(
            song("s2", "Second", "A", duration = 200.0),
            song("s1", "First", "B", duration = 100.0),
        )
        assertNull(CarBrowse.resumePlan(emptyList(), "s1", 10_000L))

        // First car start (no history): starts at newest song, position 0
        val fresh = CarBrowse.resumePlan(songs, null, 0L)!!
        assertEquals(0, fresh.startIndex)
        assertEquals(0L, fresh.positionMs)

        // Resumes mid-song
        val mid = CarBrowse.resumePlan(songs, "s1", 45_000L)!!
        assertEquals(1, mid.startIndex)
        assertEquals(45_000L, mid.positionMs)

        // Within 5s of end -> restarts from 0
        val nearEnd = CarBrowse.resumePlan(songs, "s1", 97_000L)!!
        assertEquals(1, nearEnd.startIndex)
        assertEquals(0L, nearEnd.positionMs)
    }

    @Test fun categoryAndArtistArtworkPreferRealPhotosAndStayDistinct() {
        val noArt = Kept("s1", "Audio Only", "Unknown", 120.0, false, File(root, "s1"), pinned = false,
            md5 = mapOf("song.json" to "a"))
        val singerOnly = Kept("s2", "Man Amadeam", "Googoosh", 200.0, false, File(root, "s2"), pinned = false,
            md5 = mapOf("song.json" to "b"), singerPicture = "/singers/032e0f48cb46-a3a960.jpg")
        val withThumb = Kept("s3", "Gheysar", "Dariush", 210.0, false, File(root, "s3"), pinned = false,
            md5 = mapOf("song.json" to "c", "thumb.jpg" to "deadbeef1234"))

        // Category picks real thumb even if first song has none; sibling categories avoid reusing same art.
        val used = mutableSetOf<String>()
        assertEquals("s3", CarBrowse.pickCategoryArtSong(listOf(noArt, singerOnly, withThumb), used)?.id)
        assertEquals("s2", CarBrowse.pickCategoryArtSong(listOf(noArt, singerOnly, withThumb), used)?.id)
        // Falls back to reusing real art before returning null, and returns null when none exist.
        assertEquals("s3", CarBrowse.pickCategoryArtSong(listOf(noArt, withThumb), used)?.id)
        assertNull(CarBrowse.pickCategoryArtSong(listOf(noArt), used))

        // Artist art prefers singer portrait, then online/local song thumbnail, else generated card.
        assertEquals(CarBrowse.ArtistArt.Singer("/singers/032e0f48cb46-a3a960.jpg"),
            CarBrowse.pickArtistArt(CarBrowse.ArtistGroup("artist:googoosh", "Googoosh", listOf(noArt, singerOnly))))
        assertEquals(CarBrowse.ArtistArt.Song(withThumb),
            CarBrowse.pickArtistArt(CarBrowse.ArtistGroup("artist:dariush", "Dariush", listOf(noArt, withThumb))))
        assertEquals(CarBrowse.ArtistArt.Card,
            CarBrowse.pickArtistArt(CarBrowse.ArtistGroup("artist:unknown", "Unknown", listOf(noArt))))

        // Stable art version tag changes when artwork upgrades from card -> singer -> thumb.
        assertEquals("card", CarBrowse.songArtTag(noArt))
        assertEquals("s-032e0f48cb46-a3a960", CarBrowse.songArtTag(singerOnly))
        assertEquals("m-deadbeef", CarBrowse.songArtTag(withThumb))

        // Monogram skips punctuation and handles Persian and Latin cleanly.
        assertEquals("A", CarBrowse.monogram("Ashvan [ GuitarMusics.com ]"))
        assertEquals("W", CarBrowse.monogram("[www.DarvishMusic.Com]"))
        assertEquals("ه", CarBrowse.monogram("هوش مصنوعی"))
        assertEquals("", CarBrowse.monogram("..."))
    }
}
