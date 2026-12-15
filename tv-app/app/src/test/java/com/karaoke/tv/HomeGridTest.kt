package com.karaoke.tv

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class HomeGridTest {
    // Two songs in a playlist, nine ready: lines of four, 10 high, names 3 high, 2 between lists.
    private val grid = HomeGrid(listOf(2, 9), perRow = 4, headH = 3f, lineH = 10f, gap = 2f, start = 1f)

    @Test fun everyListHasItsNameThenItsLines() {
        assertEquals(listOf(1f, 16f), grid.groupTops)
        assertEquals(listOf(4f, 19f, 29f, 39f), grid.lines.map { it.top })
        assertEquals(listOf(2, 4, 4, 1), grid.lines.map { it.count })
        assertEquals(listOf(true, true, false, false), grid.lines.map { it.first })
        assertEquals(listOf(0, 0, 4, 8), grid.lines.map { it.from })
    }

    @Test fun downAndUpKeepTheColumnOrTakeTheLastCardOfAShorterLine() {
        assertEquals(2 to 3, grid.vertical(1, 3, down = true))
        assertEquals(3 to 0, grid.vertical(2, 3, down = true))
        assertEquals(0 to 1, grid.vertical(1, 3, down = false))
        assertEquals(-1 to 0, grid.vertical(0, 1, down = false))
        assertNull(grid.vertical(3, 0, down = true))
    }

    @Test fun aListsFirstLineComesWithItsName() {
        assertEquals(0f, grid.scrollFor(0, headMargin = 1f, lineMargin = 1.5f))
        assertEquals(15f, grid.scrollFor(1, headMargin = 1f, lineMargin = 1.5f))
        assertEquals(27.5f, grid.scrollFor(2, headMargin = 1f, lineMargin = 1.5f))
    }

    @Test fun theWindowStopsAtBothEnds() {
        assertEquals(0..3, grid.window(0, 2, 3))
        assertEquals(1..3, grid.window(3, 2, 3))
    }

    @Test fun anEmptyListStillHasALine() {
        val empty = HomeGrid(listOf(0), perRow = 4, headH = 3f, lineH = 10f, gap = 2f, start = 1f)
        assertEquals(1, empty.lines.size)
        assertEquals(0, empty.lines[0].count)
        assertEquals(1 to 0, HomeGrid(listOf(1, 0), 4, 3f, 10f, 2f, 1f).vertical(0, 0, down = true))
    }
}
