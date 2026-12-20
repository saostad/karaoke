package com.karaoke.tv.car

import org.json.JSONObject

/** One sung line: when its first word starts and its last word ends (seconds), and its words. */
data class Line(val start: Double, val end: Double, val text: String)

/** What the car screen shows at a moment: the line being sung (null in a gap), and the next. */
data class Shown(val now: String?, val next: String?)

/** How the player shows the lines (the website's settings, as on the other screens). */
data class LyricRules(
    val leadIn: Double = 1.5, // a line shows this long before its first word
    val clearGap: Double = 5.0, // before a pause at least this long...
    val clearAfter: Double = 2.0, // ...a line leaves this long after its last word
    val skipIntro: Boolean = true,
    val skipIntroSeconds: Double = 17.0, // start this long before the first word
) {
    companion object {
        /** From the website's catalog.json "settings"; what is missing keeps its default. */
        fun from(settings: JSONObject?): LyricRules {
            val d = LyricRules()
            if (settings == null) return d
            return LyricRules(
                settings.optDouble("lead_in_seconds", d.leadIn),
                settings.optDouble("lyrics_clear_gap", d.clearGap),
                settings.optDouble("lyrics_clear_after", d.clearAfter),
                settings.optBoolean("skip_intro", d.skipIntro),
                settings.optDouble("skip_intro_seconds", d.skipIntroSeconds),
            )
        }
    }
}

/**
 * A song's timed lyrics, timed as the player in static/app.js times them (lineShowTimes,
 * lineClearTimes, introSkip): `offsetMs` is the song's sync (positive: the lyrics come later).
 */
class Lyrics(val lines: List<Line>, private val offsetMs: Int, private val rules: LyricRules,
             /** When the last word sung ends (seconds, on the lyrics' clock); -1: nothing is sung. */
             private val lastWord: Double = lines.maxOfOrNull { it.end } ?: -1.0) {
    private val showAt = lines.mapIndexed { i, ln ->
        val prevEnd = if (i > 0) lines[i - 1].end else 0.0
        minOf(ln.start, maxOf(ln.start - rules.leadIn, prevEnd))
    }
    private val clearAt = lines.mapIndexed { i, ln ->
        val next = lines.getOrNull(i + 1)
        if (rules.clearGap <= 0) Double.POSITIVE_INFINITY
        else if (next == null || next.start - ln.end >= rules.clearGap) ln.end + rules.clearAfter
        else Double.POSITIVE_INFINITY
    }

    /** What to show `seconds` into the song. */
    fun at(seconds: Double): Shown {
        val t = seconds - offsetMs / 1000.0 // the lyrics' clock
        val i = showAt.indexOfLast { it <= t }
        if (i >= 0 && t < clearAt[i]) return Shown(lines[i].text, lines.getOrNull(i + 1)?.text)
        return Shown(null, lines.getOrNull(i + 1)?.text)
    }

    /** Where a song starts: a little before its first word, if the intro is skipped (ms). */
    fun startMs(): Long {
        val first = lines.firstOrNull() ?: return 0
        if (!rules.skipIntro) return 0
        val at = first.start + offsetMs / 1000.0 - rules.skipIntroSeconds
        return if (at > 0) (at * 1000).toLong() else 0
    }

    /** When the radio's presenter starts, on the song's clock (static/radio.js talkTime): [after]
     *  seconds behind the last word sung; null: at the song's end (nothing is sung, or it is
     *  over by then). */
    fun talkAt(after: Double, duration: Double): Double? {
        val at = lastWord + offsetMs / 1000.0 + after
        return if (lastWord < 0 || at >= duration - 1) null else at
    }

    companion object {
        /** From a published song (songs/<id>.json). Lines without words are left out. */
        fun of(song: JSONObject, rules: LyricRules): Lyrics {
            val out = mutableListOf<Line>()
            var lastWord = -1.0
            val lines = song.getJSONObject("lyrics").getJSONObject("data").getJSONArray("lines")
            for (i in 0 until lines.length()) {
                val ln = lines.getJSONObject(i)
                val words = ln.optJSONArray("words") ?: continue
                if (words.length() == 0) continue
                val text = (0 until words.length()).joinToString(" ") {
                    words.getJSONObject(it).getString("text").trim()
                }
                val first = words.getJSONObject(0).getDouble("start")
                val last = words.getJSONObject(words.length() - 1).getDouble("end")
                for (w in 0 until words.length()) lastWord = maxOf(lastWord, words.getJSONObject(w).optDouble("end", last))
                out += Line(ln.optDouble("start", first), ln.optDouble("end", last), text)
            }
            return Lyrics(out, song.optInt("offset_ms", 0), rules, lastWord)
        }
    }
}
