package com.karaoke.tv.car

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

/** The car shows the lines when the player in static/app.js does (lineShowTimes, lineClearTimes, introSkip). */
class LyricsTest {
    private fun song(offsetMs: Int = 0) = JSONObject("""{"offset_ms": $offsetMs, "lyrics": {"data": {"lines": [
        {"start": 20.0, "end": 22.0, "words": [{"text": "Para", "start": 20.0, "end": 20.5}, {"text": "bailar ", "start": 20.5, "end": 22.0}]},
        {"start": 23.0, "end": 25.0, "words": [{"text": "la bamba", "start": 23.0, "end": 25.0}]},
        {"start": 26.0, "end": 26.0, "words": []},
        {"start": 40.0, "end": 42.0, "words": [{"text": "تو", "start": 40.0, "end": 42.0}]}]}}}""")

    private val rules = LyricRules(leadIn = 1.5, clearGap = 5.0, clearAfter = 2.0, skipIntro = true, skipIntroSeconds = 17.0)

    @Test fun linesShowAWhileBeforeTheirFirstWordAndLeaveBeforeALongPause() {
        val l = Lyrics.of(song(), rules)
        assertEquals(listOf("Para bailar", "la bamba", "تو"), l.lines.map { it.text })
        assertEquals(Shown(null, "Para bailar"), l.at(18.0))
        assertEquals(Shown("Para bailar", "la bamba"), l.at(18.6)) // 1.5 s early
        assertEquals(Shown("Para bailar", "la bamba"), l.at(21.9)) // not before the last one ends
        assertEquals(Shown("la bamba", "تو"), l.at(22.1))
        assertEquals(Shown("la bamba", "تو"), l.at(26.9)) // 2 s after it, before the 15 s pause
        assertEquals(Shown(null, "تو"), l.at(27.1))
        assertEquals(Shown("تو", null), l.at(39.0))
        assertEquals(Shown(null, null), l.at(44.5))
    }

    @Test fun syncMovesTheLyricsAndTheStart() {
        val later = Lyrics.of(song(offsetMs = 1000), rules)
        assertEquals(Shown(null, "Para bailar"), later.at(19.0))
        assertEquals(Shown("Para bailar", "la bamba"), later.at(19.6))
        assertEquals(4000L, later.startMs()) // 20 + 1 - 17
        assertEquals(0L, Lyrics.of(song(), rules.copy(skipIntro = false)).startMs())
        assertEquals(0L, Lyrics.of(song(), rules.copy(skipIntroSeconds = 30.0)).startMs())
    }

    @Test fun theWebsitesSettingsAreUsedAndMissingOnesKeepTheirDefaults() {
        val r = LyricRules.from(JSONObject("""{"lead_in_seconds": 0.5, "skip_intro": false}"""))
        assertEquals(LyricRules(leadIn = 0.5, skipIntro = false), r)
        assertEquals(LyricRules(), LyricRules.from(null))
    }
}
