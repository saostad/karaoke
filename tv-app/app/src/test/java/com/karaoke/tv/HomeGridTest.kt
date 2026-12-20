package com.karaoke.tv

import com.karaoke.tv.TvHome.Group
import com.karaoke.tv.TvHome.Song
import org.junit.Assert.*
import org.junit.Test

class HomeGridTest {
    @Test fun remoteTraversesTheBannerButtonsAndShelvesInDisplayOrder() {
        val grid = HomeGrid(listOf(5, 20, 6), 4, true)
        grid.remember(0, 3)
        grid.remember(1, 11)
        val rows = listOf(HomeGrid.TOOLBAR to 0, 0 to 3, HomeGrid.QUICK_PLAY to 0, 1 to 11, 2 to 0)
        for ((upper, lower) in rows.zipWithNext()) {
            assertEquals(lower, grid.vertical(upper.first, down = true, quickPlay = true))
            assertEquals(upper, grid.vertical(lower.first, down = false, quickPlay = true))
        }
        assertNull(grid.vertical(HomeGrid.TOOLBAR, down = false, quickPlay = true))
        assertNull(grid.vertical(2, down = true, quickPlay = true))
    }

    @Test fun remoteSkipsOnlyTheRowsThatAreHidden() {
        val filtered = HomeGrid(listOf(6, 10), 4, false)
        assertEquals(HomeGrid.QUICK_PLAY to 0, filtered.vertical(0, down = false, quickPlay = true))
        assertEquals(0 to 0, filtered.vertical(HomeGrid.QUICK_PLAY, down = true, quickPlay = true))
        assertEquals(HomeGrid.TOOLBAR to 0, filtered.vertical(HomeGrid.QUICK_PLAY, down = false, quickPlay = true))
        assertEquals(HomeGrid.QUICK_PLAY to 0, filtered.vertical(HomeGrid.TOOLBAR, down = true, quickPlay = true))
        assertEquals(0 to 0, filtered.vertical(HomeGrid.TOOLBAR, down = true))
        assertEquals(HomeGrid.TOOLBAR to 0, filtered.vertical(0, down = false))
        val picks = HomeGrid(listOf(4, 5), 4, true)
        assertEquals(1 to 0, picks.vertical(0, down = true))
        assertEquals(0 to 0, picks.vertical(1, down = false))
        val bannerOnly = HomeGrid(listOf(5), 4, true)
        assertNull(bannerOnly.vertical(HomeGrid.QUICK_PLAY, down = true, quickPlay = true))
    }

    @Test fun oneRowPerGroupRegardlessOfLength() {
        val grid = HomeGrid(listOf(5, 20, 86, 1), 4, true)
        grid.remember(1, 10)
        assertEquals(1 to 11, grid.horizontal(1, right = true))
        assertEquals(2 to 0, grid.vertical(1, down = true))
        grid.remember(2, 85)
        assertNull(grid.horizontal(2, right = true))
        assertEquals(2 to 84, grid.horizontal(2, right = false))
        assertEquals(1 to 10, grid.vertical(2, down = false))
        assertEquals(3 to 0, grid.vertical(2, down = true))
        assertNull(grid.vertical(3, down = true))
        assertEquals(-1 to 0, grid.vertical(0, down = false))
        assertEquals(1..3, grid.window(0, 2, 3))
    }

    @Test fun selectionIsVisibleForEveryDensityAndRowLength() {
        for (n in 1..20) for (across in 3..6) {
            val grid = HomeGrid(listOf(n), across, false)
            assertEquals(0..0, grid.window(0, 2, 3))
            for (i in 0 until n) {
                grid.remember(0, i)
                assertTrue(i - grid.start(0) in 0 until across)
            }
            assertEquals(maxOf(0, n - across), grid.start(0))
        }
    }

    private val songs = (0..35).map {
        Song("s$it", "Title $it", if (it == 0) " A " else ('a' + it % 6).toString(),
            if (it % 2 == 0) "2:05" else "4:30", true, it % 3 == 0, 0, "", 0, "", "picture", "")
    }
    private val library = Group("library", "Ready to sing", "", false, songs)
    private val playlist = Group("playlist-1", "Party", "", true, songs.take(2))

    @Test fun dailyPicksRotateAndStayStableWhenAPlayChangesTheOrder() {
        val first = HomeShelves.build(listOf(library), false, 100).first()
        assertEquals("picks", first.key)
        assertEquals(5, first.songs.size)
        val reversed = Group("library", "", "", false, songs.reversed())
        assertEquals(first.songs, HomeShelves.build(listOf(reversed), false, 100).first().songs)
        assertNotEquals(first.songs.first(), HomeShelves.build(listOf(library), false, 101).first().songs.first())
    }

    @Test fun categoriesKeepTheCorrectSongsAndEveryArtistHasOneShelf() {
        val rows = HomeShelves.build(listOf(playlist, library), false, 100)
        val byKey = rows.associateBy { it.key }
        assertEquals(rows.size, byKey.size)
        assertEquals(songs.take(20), rows[1].songs)
        assertEquals(songs.filter { it.video }.toSet(), byKey.getValue("videos").songs.toSet())
        assertEquals(songs.filter { it.duration == "2:05" }.toSet(), byKey.getValue("short").songs.toSet())
        assertEquals(songs, byKey.getValue("library").songs)
        assertSame(playlist, byKey["playlist-1"])
        assertEquals(6, rows.count { it.key.startsWith("artist:") })
        assertEquals(6, byKey.getValue("artist:a").songs.size)
    }

    @Test fun overlappingShelvesVaryArtistsAndSongsWithoutMovingOnRefresh() {
        val batch = (0 until 400).map {
            Song("song$it", "Title", "Artist ${it / 8}", if (it % 8 == 0) "3:30" else "2:05",
                true, it == 0, 0, "", 0, "", "", "")
        }
        fun shelves(seed: Int) = Discovery.rows(batch, 100, emptyList(), emptyList(), varietySeed = seed)
            .filter { it.key in listOf("audio", "short", "quick", "mix") }
        val rows = shelves(77)
        assertEquals(rows, shelves(77))
        assertNotEquals(rows, shelves(78))
        assertEquals(80, rows.flatMap { it.songs.take(20) }.distinctBy { it.id }.size)
        assertEquals(20, rows.flatMap { it.songs.take(5) }.distinctBy { it.artist }.size)
    }

    @Test fun filteringAndEmptyStatesKeepTheServersRows() {
        assertEquals(listOf(library), HomeShelves.build(listOf(library), true, 1))
        val empty = Group("library", "", "", false, emptyList())
        assertEquals(listOf(empty), HomeShelves.build(listOf(empty), false, 1))
    }

    @Test fun olderServersCanUseTheTvsRecentHistory() {
        val history = listOf("s7", "deleted", "s2", "s7")
        val groups = HomeShelves.build(listOf(library), false, 1, history)
        assertEquals(listOf(songs[7], songs[2]), groups.single { it.key == "again" }.songs)
    }
}
