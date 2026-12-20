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

    @Test fun aStoryIsHeardOnceInsteadOfAnExtraAnnouncement() {
        val from = RadioManifest.from(JSONObject("""{"on":true,"langs":{"fa":{}},
            "songs":{"a":{"lang":"fa","out":"out","stories":[{"clip":"fact","source":"https://example.test"}],
                "music":[[0,28],[62,68]]},"b":{"next":"intro"}}}"""))
        fun play(chance: Int, heard: Set<String>) =
            RadioPlan.clips(1, "a", "b", from, RadioRules(storyChance = chance), 9, 0, heard = heard)
                .map { it.clip }
        assertEquals(listOf("fact", "intro"), play(100, emptySet()))
        assertEquals(listOf("out", "intro"), play(100, setOf("fact")))
        assertEquals(listOf("out", "intro"), play(0, emptySet()))
        assertEquals(listOf(0L..28000L, 62000L..68000L), from.songs["a"]!!.music)
    }

    @Test fun musicalPausesAndShortOutrosMatchTheWebPlayer() {
        val rules = RadioRules.from(JSONObject("""{"radio_duck_seconds":1,"radio_fade_seconds":2,
            "radio_music_gap":2,"radio_music_peak":70,"radio_music_level":20}"""))
        val mix = RadioMix(rules, listOf("out", "chime", "ident", "next").map { it to 2000L })
        assertEquals(15000L, mix.duration)
        assertEquals(listOf(null, 0, null, 1, 2, null, 3, null), mix.parts.map { it.sound })
        assertEquals(1f, mix.gain(0, 0, false), 0.001f)
        assertEquals(0f, mix.gain(0, 0, true), 0.001f)
        assertEquals(0.2f, mix.gain(1, 1000, true), 0.001f)
        assertEquals(0.7f, mix.gain(2, 1000, true), 0.001f)
        assertEquals(0f, mix.gain(7, 2000, true), 0.001f)
        assertNull(mix.bedStart(100000, 15000))
        assertEquals(42500L, mix.bedStart(100000, 14000))
        assertEquals(6500L, mix.bedStart(100000, 35000, listOf(0L..28000L, 62000L..68000L)))
        assertEquals(0L, mix.bedStart(5000, 0))
        assertNull(mix.bedStart(100000, 20000, listOf(0L..100000L)))
    }

    @Test fun openingAndMusicEndOnTheSameCueAsTheWebPlayer() {
        val station = RadioManifest.from(JSONObject("""{"on":true,"chime":"bell","beds":["one","two","three"],
            "langs":{"fa":{"opening":["start"],"ident":["id"],"next":["generic"]}},
            "songs":{"a":{"lang":"fa","out":"out"},"b":{"lang":"fa","next":"intro"}}}"""))
        assertEquals("start", station.opening("a"))
        assertNull(radio.opening("a"))
        assertEquals(listOf("one","two","three","one"), (0..3).map { station.bed(it) })
        val rules = RadioRules()
        fun parts(n: Int, next: String) =
            RadioPlan.clips(n, "a", next, station, rules, 9, 0, opened = true).map { it.clip }
        assertEquals(listOf("out", "intro"), parts(0, "b"))
        assertEquals(listOf("out", "generic"), parts(1, "a"))
        assertEquals(listOf("out", "id", "intro"), parts(2, "b"))
        val mix = RadioMix(rules, listOf("next" to 6900L))
        assertEquals(10000L, mix.duration)
        assertEquals(14000L, mix.stationOffset(24000L))
        assertEquals(0L, mix.stationOffset(10000L))
        assertEquals(2000L, mix.stationOffset(4000L))
        assertEquals(false, rules.skipIntro)
        assertEquals(true, RadioRules.from(JSONObject("""{"radio_skip_intro":true}""")).skipIntro)
    }
}
