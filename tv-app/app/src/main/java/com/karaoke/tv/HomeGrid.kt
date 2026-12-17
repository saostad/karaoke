package com.karaoke.tv

/** One horizontal shelf per group. The daily picks live in the banner above the shelves. */
class HomeGrid(
    val sizes: List<Int>,
    val perRow: Int,
    val featured: Boolean,
) {
    val firstRow = if (featured) 1 else 0
    private val cursors = IntArray(sizes.size)

    fun cursor(row: Int) = cursors[row]

    fun remember(row: Int, column: Int) {
        cursors[row] = column.coerceIn(0, (sizes[row] - 1).coerceAtLeast(0))
    }

    /** Leave a song ahead in view until the end, then let focus reach the last slot. */
    fun start(row: Int): Int =
        (cursor(row) - perRow + 2).coerceIn(0, (sizes[row] - perRow).coerceAtLeast(0))

    fun horizontal(row: Int, right: Boolean): Pair<Int, Int>? {
        val to = cursor(row) + if (right) 1 else -1
        return if (to in 0 until sizes[row]) row to to else null
    }

    /** Row -1 is the toolbar. Every shelf remembers its own song. */
    fun vertical(row: Int, down: Boolean): Pair<Int, Int>? {
        val to = row + if (down) 1 else -1
        if (to < 0) return -1 to 0
        return if (to in sizes.indices) to to cursor(to) else null
    }

    fun window(row: Int, before: Int, after: Int): IntRange =
        maxOf(firstRow, row - before)..minOf(sizes.lastIndex, maxOf(row, firstRow) + after)
}
