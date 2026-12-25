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

    @Test fun birthdayPrecedesSongEvenOnDuetSlotAndUsesGregorianMonth() {
        val station = RadioManifest.from(JSONObject("""{"on":true,
            "langs":{"fa":{"duets":["duet"],"fahrenheit":{"59":"us"},"temp":{"59":"other"}},
                "en":{"birthdays":{"any":"wish","12":"dec","1":"jan"}}},
            "songs":{"a":{"lang":"fa","out":"out"},"b":{"lang":"en","next":"wish"}}}"""))
        fun play(month: Int) = RadioPlan.clips(1, "a", "b", station, RadioRules(dialogueEvery=1),
            9, 1, month=month).last()
        assertEquals("dec", station.opening("b", month=12))
        assertEquals(RadioClip("next", "dec"), play(12))
        assertEquals(RadioClip("next", "jan"), play(1))
        assertEquals(RadioClip("next", "wish"), play(5))
        fun forecast(unit: String) = RadioPlan.weatherClips(station, "a", RadioWeather("sun", 59, unit)).single().clip
        assertEquals("us", forecast("fahrenheit"))
        assertEquals("other", forecast("celsius"))
    }

    @Test fun recitalOnlyFollowsItsOwnSongAndRotatesWithStories() {
        val station = RadioManifest.from(JSONObject("""{"on":true,"langs":{"fa":{}},
            "songs":{"a":{"lang":"fa","out":"recap","next":"intro","stories":[
                {"clip":"verse","kind":"recital"},{"clip":"fact","source":"https://example.org"}]},
                "b":{"lang":"fa","out":"other","next":"next"}}}"""))
        fun play(song: String, next: String, heard: Set<String>) =
            RadioPlan.clips(0, song, next, station, RadioRules(storyChance=100),
                9, 1, heard=heard, opened=true).map { it.clip }
        assertEquals(listOf("verse", "next"), play("a", "b", setOf("fact")))
        assertEquals(listOf("fact", "next"), play("a", "b", setOf("verse")))
        assertEquals(listOf("recap", "next"), play("a", "b", setOf("verse", "fact")))
        assertEquals(listOf("other", "intro"), play("b", "a", emptySet()))
    }

    @Test fun interludesAlternateOutsideTheSpeechBed() {
        val station = RadioManifest.from(JSONObject("""{"on":true,"interludeEvery":4,
            "interludes":[{"song":"x","clip":"i1"},{"song":"y","clip":"i2"}],
            "langs":{"fa":{"ident":["id"]}},"songs":{"a":{"out":"out"},"b":{"next":"next"}}}"""))
        assertEquals(listOf("i1", "out", "next"), said(3, from = station))
        assertEquals(listOf("out", "next", "i2"), said(7, from = station))
        assertEquals(listOf("id", "next"), said(3, song = "x", from = station))
        val speech = listOf("next" to 2500L, "closing" to 1400L)
        val cut = "interlude" to 6500L
        val normal = RadioMix(RadioRules(), speech)
        val before = RadioMix(RadioRules(), listOf(cut) + speech)
        val after = RadioMix(RadioRules(), speech + cut)
        assertEquals(0L, before.startMs(0))
        assertEquals(normal.startMs(0) + cut.second, before.startMs(1))
        assertEquals(normal.duration, after.startMs(2))
        assertEquals(normal.duration + cut.second, after.duration)
        assertEquals(normal.stationOffset(60000), after.stationOffset(60000))
        assertEquals(0f, before.gain(0, 500), 0f)
        assertEquals(0f, after.gain(after.parts.lastIndex, 500), 0f)
        assertEquals(0f, before.gain(1, 0), 0f)
    }

    @Test fun recordedDuetIncludesItsOwnMusicAndEnding() {
        val station = RadioManifest.from(JSONObject("""{"on":true,"days":{"2026-12-21":["yalda"]},"beds":["bed"],"endings":{"bed":"end"},
            "langs":{"fa":{"duets":["guess","cassette"],"occasions":{"yalda":"greeting"}}},
            "songs":{"a":{"lang":"fa","out":"out"},"b":{"lang":"fa","next":"intro"}}}"""))
        val rules = RadioRules(dialogueEvery = 5)
        fun clips(heard: Set<String>, date: String = "") =
            RadioPlan.clips(4, "a", "b", station, rules, 9, 0, heard = heard, date = date)
        assertEquals(listOf(RadioClip("duet", "cassette")), clips(setOf("guess")))
        assertEquals("out", clips(setOf("guess", "cassette")).first().clip)
        assertEquals("greeting", clips(emptySet(), "2026-12-21").first().clip)
        val mix = RadioMix(rules, listOf("duet" to 22000L))
        assertEquals(22000L, mix.duration)
        assertEquals(0L, mix.startMs(0))
        assertEquals(0f, mix.gain(0, 500), 0f)
    }

    @Test fun dialogueIsOneSlotAndNeverReplacesAnOccasionOrTheNextSong() {
        val station = RadioManifest.from(JSONObject("""{"on":true,"days":{"2026-12-21":["yalda"]},"beds":["bed"],"endings":{"bed":"end"},
            "langs":{"fa":{"dialogues":["duet"],"occasions":{"yalda":"greeting"}},"en":{}},
            "songs":{"a":{"lang":"fa","out":"out","stories":[{"clip":"story"}]},
                     "b":{"lang":"en","out":"english","next":"intro"}}}"""))
        val rules = RadioRules.from(JSONObject("""{"radio_dialogue_every":2,"radio_story_chance":100}"""))
        fun clips(song: String = "a", heard: Set<String> = emptySet(), date: String = "",
                  settings: RadioRules = rules) =
            RadioPlan.clips(1, song, "b", station, settings, 9, 0, heard = heard, date = date)
                .map { it.clip }
        assertEquals(listOf("duet", "intro", "end"), clips())
        assertEquals(listOf("story", "intro", "end"), clips(heard = setOf("duet")))
        assertEquals(listOf("story", "intro", "end"), clips(settings = rules.copy(dialogueEvery = 0)))
        assertEquals(listOf("greeting", "intro", "end"), clips(date = "2026-12-21"))
        assertEquals(listOf("english", "intro", "end"), clips("b"))
    }

    @Test fun stationClosingIsSeparateFromMusicAndFollowsTheFinalVoice() {
        val station = radio.copy(beds = listOf("bed"), endings = mapOf("bed" to "end"))
        assertEquals(listOf("a-out", "b-next", "end"), said(1, from = station))
        assertEquals(listOf("a-out", "b-next"), said(1, from = station, rules = RadioRules(chime = false)))
        val rules = RadioRules(duckMs = 1000L, gapMs = 1000L, fadeMs = 2000L)
        val mix = RadioMix(rules, listOf("news" to 90000L, "next" to 4000L, "closing" to 2000L))
        assertEquals(96000L, mix.startMs(2))
        assertEquals(98000L, mix.duration)
        assertEquals(0f, mix.gain(mix.parts.lastIndex, 2000L), 0f)
    }

    @Test fun newsTakesPriorityAndListenerNotesWaitForTheirBreak() {
        val m = RadioManifest.from(JSONObject("""{"on":true,"contact":{"every":3},"segments":[
          {"id":8,"what":"listener","start":20,"end":800,"clip":"1111111111111111.mp3"},
          {"id":1,"what":"news","start":100,"end":200,"clip":"2222222222222222.mp3"}
        ]}"""))
        assertNull(m.dueSegment(0, 99, emptySet()))
        assertEquals("news1", m.dueSegment(2, 99, emptySet(), 1)?.key)
        assertEquals("news1", m.dueSegment(2, 100, emptySet())?.key)
        assertEquals("listener8", m.dueSegment(2, 100, setOf("news1"))?.key)
        assertNull(m.dueSegment(1, 200, emptySet()))
        assertNull(m.dueSegment(2, 200, setOf("listener8")))
        assertNull(m.dueSegment(2, 800, emptySet()))
    }

    @Test fun preloadsEachMissingStemThroughItsLastByteAndClosesIt() {
        val requested = mutableListOf<String>()
        val remaining = mutableListOf<Int>()
        preloadStems { name ->
            requested.add(name)
            object : java.io.ByteArrayInputStream(ByteArray(DEFAULT_BUFFER_SIZE + 1)) {
                override fun close() { remaining.add(available()); super.close() }
            }
        }
        assertEquals(listOf("instrumental.mp3", "vocals.mp3"), requested)
        assertEquals(listOf(0, 0), remaining)
        assertEquals(listOf("fa-rain", "fa-cold"), RadioPlan.weatherClips(radio, "a", RadioWeather("rain", -3)).map { it.clip })
    }

    @Test fun whatIsSaidBetweenTwoSongs() {
        assertEquals(listOf("a-out", "fa-hello", "b-next", "chime"), said(0))
        assertEquals(listOf("a-out", "b-next"), said(1))
        assertEquals(listOf("a-out", "fa-id", "fa-9", "m1", "b-next", "chime"), said(2))
        assertEquals(listOf("a-out", "fa-9", "fa-rain", "fa-cold", "m2", "b-next"), said(5))
        assertEquals(listOf("a-out", "fa-hello", "b-next"), said(0, rules = RadioRules(chime = false)))
    }

    @Test fun specialDayMessagesTakeTurnsAndDoNotRepeatInAnotherLanguage() {
        val day = RadioPlan.day(java.util.GregorianCalendar(2026, 11, 25, 0, 1))
        assertEquals("2026-12-25", day)
        val station = RadioManifest.from(JSONObject("""{"on":true,"days":{"2026-12-25":["x","x-2"]},
            "langs":{"fa":{"occasions":{"x":"fa-1","x-2":"fa-2"}},"en":{"occasions":{"x":"en-1","x-2":"en-2"}}},
            "songs":{"a":{"lang":"fa","stories":[{"clip":"story"}]},
                     "b":{"lang":"en","out":"b-out","next":"b-next"}}}"""))
        fun play(n: Int, song: String, vararg heard: String, date: String = day, every: Int = 4) =
            RadioPlan.clips(n, song, "b", station, RadioRules(storyChance = 100, occasionEvery = every), 9, 0,
                heard = heard.toSet(), opened = true, date = date).first().clip
        assertEquals("fa-1", play(0, "a"))
        assertEquals("b-out", play(1, "b", "fa-1"))
        assertEquals("en-2", play(3, "b", "fa-1"))
        assertEquals("story", play(7, "a", "fa-1", "en-2"))
        assertEquals("story", play(3, "a", "fa-1", every = 0))
        assertEquals("story", play(0, "a", date = "2026-12-26"))
    }

    @Test fun songsWithoutNamesStillHearTheStation() {
        assertEquals(listOf("fa-id", "fa-next", "chime"), said(1, song = "c", next = "c"))
    }

    @Test fun nothingIsSaidWhenThePresenterIsOffOrNeverSpoke() {
        assertEquals(emptyList<String>(), said(0, from = RadioManifest.from(JSONObject("""{"on": false, "langs": {}, "messages": [], "songs": {}}"""))))
        assertEquals(emptyList<String>(), said(0, from = radio.copy(on = false)))
        assertEquals(emptyList<String>(), said(0, from = RadioManifest.from(null)))
    }

    @Test fun chooseTheMinuteOfSpeechAcrossTheHour() {
        val times = mapOf("2:58" to "before", "3:00" to "three", "3:02" to "after")
        val catalog = radio.copy(langs = mapOf("fa" to RadioSays(time = times)))
        val clips = listOf(14 to 58, 15 to 0, 15 to 2).map { (h, m) ->
            RadioPlan.clips(2, "a", "b", catalog, RadioRules(timeEvery = 3), h, m)
                .single { it.what == "time" }.clip
        }
        assertEquals(listOf("before", "three", "after"), clips)
        val rules = RadioRules()
        val mix = RadioMix(rules, listOf("out" to 3500L, "time" to 1200L))
        assertEquals(rules.duckMs + 3500L + rules.gapMs, mix.startMs(1))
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

    @Test fun onlyPreloadingIsTimedAndOldLyricDelaysAreIgnored() {
        assertEquals(RadioRules(), RadioRules.from(JSONObject("""{"radio_talk_after":0.2}""")))
        assertEquals(90000L, RadioRules().preloadMs)
        assertEquals(5000L, RadioRules.from(JSONObject("""{"radio_preload_seconds":5}""")).preloadMs)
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
        assertEquals(0f, mix.gain(0, 0), 0.001f)
        assertEquals(0.2f, mix.gain(1, 1000), 0.001f)
        assertEquals(0.7f, mix.gain(2, 1000), 0.001f)
        assertEquals(0f, mix.gain(7, 2000), 0.001f)
        assertEquals(42500L, mix.bedStart(100000))
        assertEquals(6500L, mix.bedStart(100000, listOf(0L..28000L, 62000L..68000L)))
        assertEquals(0L, mix.bedStart(5000))
        assertEquals(42500L, mix.bedStart(100000, listOf(0L..100000L)))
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
