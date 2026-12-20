package com.karaoke.tv.car

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The car's radio says what the other screens say (static/radio.js; tests/test_radio.py has the same cases). */
class RadioPlanTest {
    private val radio = RadioManifest.from(JSONObject("""{"on": true, "chime": "chime", "messages": ["m1", "m2"],
        "langs": {"fa": {"ident": ["fa-id"], "hello": {"morning": "fa-hello"}, "next": ["fa-next"], "time": {"9:00": "fa-9"},
                         "sky": {"rain": "fa-rain"}, "temp": {"-3": "fa-cold"}},
                  "en": {"ident": ["en-id"], "hello": {}, "next": ["en-next"], "time": {}, "sky": {}, "temp": {}}},
        "songs": {"a": {"lang": "fa", "out": "a-out", "next": "a-next"},
                  "b": {"lang": "en", "out": "b-out", "next": "b-next"}, "c": {"lang": "fa"}}}"""))

    private fun said(n: Int, song: String = "a", next: String? = "b", from: RadioManifest = radio,
                     rules: RadioRules = RadioRules()) =
        RadioPlan.clips(n, song, next, from, rules, 9, 1, RadioWeather("rain", -3)).map { it.clip }

    @Test fun whatIsSaidBetweenTwoSongs() {
        assertEquals(listOf("a-out", "chime", "fa-hello", "b-next"), said(0))
        assertEquals(listOf("a-out", "b-next"), said(1))
        assertEquals(listOf("a-out", "chime", "fa-id", "fa-9", "m1", "b-next"), said(2))
        assertEquals(listOf("a-out", "fa-9", "fa-rain", "fa-cold", "m2", "b-next"), said(5))
        assertEquals(listOf("a-out", "fa-hello", "b-next"), said(0, rules = RadioRules(chime = false)))
    }

    @Test fun songsWithoutNamesStillHearTheStation() {
        assertEquals(listOf("chime", "fa-id", "fa-next"), said(1, song = "c", next = "c"))
    }

    @Test fun nothingIsSaidWhenThePresenterIsOffOrNeverSpoke() {
        assertEquals(emptyList<String>(), said(0, from = RadioManifest.from(JSONObject("""{"on": false, "langs": {}, "messages": [], "songs": {}}"""))))
        assertEquals(emptyList<String>(), said(0, from = radio.copy(on = false)))
        assertEquals(emptyList<String>(), said(0, from = RadioManifest.from(null)))
    }

    @Test fun theTimeToFiveMinutes() {
        assertEquals(listOf("12:00", "12:05", "12:00", "1:35", "12:00"),
            listOf(0 to 2, 0 to 4, 11 to 58, 13 to 33, 23 to 59).map { (h, m) -> RadioPlan.timeClip(h, m) })
    }

    @Test fun theWebsitesSettingsAndTheirDefaults() {
        assertEquals(RadioRules(), RadioRules.from(JSONObject()))
        val r = RadioRules.from(JSONObject("""{"radio_name": "Radio X", "radio_music_level": 150, "radio_chime": false}"""))
        assertEquals("Radio X", r.name)
        assertEquals(100, r.musicLevel)
        assertEquals(false, r.chime)
    }

    @Test fun thePresenterStartsAfterTheLastWord() {
        fun song(offsetMs: Int) = JSONObject("""{"offset_ms": $offsetMs, "lyrics": {"data": {"lines": [
            {"start": 5.0, "end": 151.0, "words": [{"text": "a", "start": 5.0, "end": 10.0}, {"text": "b", "start": 149.0, "end": 150.0}]},
            {"start": 160.0, "end": 160.0, "words": []}]}}}""")
        assertEquals(152.0, Lyrics.of(song(500), LyricRules()).talkAt(1.5, 200.0)!!, 1e-9) // the last word, not the line's end
        assertEquals(151.5, Lyrics.of(song(0), LyricRules()).talkAt(1.5, 153.0)!!, 1e-9)
        assertNull(Lyrics.of(song(0), LyricRules()).talkAt(1.5, 152.0)) // the song is over by then
        assertNull(Lyrics(emptyList(), 0, LyricRules()).talkAt(1.5, 200.0))
    }
}
