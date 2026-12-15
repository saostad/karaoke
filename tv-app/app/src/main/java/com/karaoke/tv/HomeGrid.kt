package com.karaoke.tv

/**
 * Where the lines of songs of the TV's home screen are (TvHome), and where ▲ ▼ go. Each list
 * (a playlist, the songs ready to sing, those being prepared) has its name, then its songs in
 * lines of [perRow]. Sizes are in pixels, or in any one unit; [lineH] is from the top of one line
 * of cards to the top of the next.
 */
class HomeGrid(
    sizes: List<Int>,
    val perRow: Int,
    headH: Float,
    lineH: Float,
    gap: Float,
    start: Float,
) {
    /** A line of a list's songs: from its [from]th, [count] of them; [top] is its cards' top. */
    class Line(val group: Int, val first: Boolean, val top: Float, val from: Int, val count: Int)

    val groupTops = ArrayList<Float>()
    val lines = ArrayList<Line>()

    init {
        var y = start
        sizes.forEachIndexed { g, n ->
            groupTops += y
            val top = y + headH
            val k = maxOf(1, (n + perRow - 1) / perRow) // an empty list still has its name
            for (i in 0 until k) {
                lines += Line(g, i == 0, top + i * lineH, i * perRow, (n - i * perRow).coerceIn(0, perRow))
            }
            y = top + k * lineH + gap
        }
    }

    /** ▲ (down = false) or ▼ from column [col] of line [at]: the line and column it goes to, the
     *  last card of a shorter line; line -1 is above the first one; null past the last line. */
    fun vertical(at: Int, col: Int, down: Boolean): Pair<Int, Int>? {
        val to = at + if (down) 1 else -1
        if (to < 0) return -1 to 0
        if (to >= lines.size) return null
        val n = lines[to].count
        return to to if (n == 0) 0 else minOf(col, n - 1)
    }

    /** How far the lines slide up with line [at] selected: the first line of a list comes with
     *  the list's name, [headMargin] under the top; other lines [lineMargin] under it. */
    fun scrollFor(at: Int, headMargin: Float, lineMargin: Float): Float {
        val l = lines.getOrNull(at) ?: return 0f
        return maxOf(0f, if (l.first) groupTops[l.group] - headMargin else l.top - lineMargin)
    }

    /** The lines from [before] lines before [at] to [after] lines after it. */
    fun window(at: Int, before: Int, after: Int): IntRange =
        maxOf(0, at - before)..minOf(lines.size - 1, at + after)
}
