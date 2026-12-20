package com.karaoke.tv

/** One horizontal shelf per group. The daily picks live in the banner above the shelves. */
class HomeGrid(
    val sizes: List<Int>,
    val perRow: Int,
    val featured: Boolean,
) {
    companion object {
        const val TOOLBAR = -1
        const val QUICK_PLAY = -2
    }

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

    /** Top to bottom: toolbar, optional daily banner, optional quick play, then shelves. */
    fun vertical(row: Int, down: Boolean, quickPlay: Boolean = false): Pair<Int, Int>? {
        if (row == TOOLBAR && !down) return null
        val aboveQuick = if (featured) 0 else TOOLBAR
        val next = when {
            row == QUICK_PLAY -> if (down) firstRow else aboveQuick
            quickPlay && down && row == aboveQuick -> QUICK_PLAY
            quickPlay && !down && row == firstRow -> QUICK_PLAY
            else -> row + if (down) 1 else -1
        }
        return when {
            next == TOOLBAR || next == QUICK_PLAY -> next to 0
            next in sizes.indices -> next to cursor(next)
            else -> null
        }
    }

    fun window(row: Int, before: Int, after: Int): IntRange =
        maxOf(firstRow, row - before)..minOf(sizes.lastIndex, maxOf(row, firstRow) + after)
}
