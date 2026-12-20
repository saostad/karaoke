package com.karaoke.tv.car

import org.json.JSONArray
import org.json.JSONObject
import kotlin.random.Random

/** One sound of a break: what it is ("out", "ident", "time", "weather", "message", "next",
 *  "chime") and its file on the website (radio/<clip>). */
data class RadioClip(val what: String, val clip: String)

/** What the presenter can say in a language (catalog.json "radio" → "langs"): file names. */
data class RadioSays(
    val ident: List<String> = emptyList(),
    val hello: Map<String, String> = emptyMap(), // morning, noon, afternoon, evening, night
    val time: Map<String, String> = emptyMap(), // "7:05"
    val sky: Map<String, String> = emptyMap(), // "clear-day", "rain", …
    val temp: Map<String, String> = emptyMap(), // "-3", "21"
    val next: List<String> = emptyList(),
)

/** A song's own sentences: its language, the one after it ("that was …") and before it ("now, …"). */
data class RadioSong(val lang: String = "", val out: String = "", val next: String = "")

/** The radio's sentences on the website (karaoke/radio.py manifest), as catalog.json lists them. */
data class RadioManifest(
    val on: Boolean = false,
    val chime: String = "",
    val langs: Map<String, RadioSays> = emptyMap(),
    val messages: List<String> = emptyList(),
    val songs: Map<String, RadioSong> = emptyMap(),
) {
    companion object {
        private fun list(a: JSONArray?) = (0 until (a?.length() ?: 0)).mapNotNull { a!!.optString(it).takeIf(String::isNotEmpty) }
        private fun map(o: JSONObject?) = o?.keys()?.asSequence()?.associateWith { o.optString(it) }
            ?.filterValues { it.isNotEmpty() }.orEmpty()

        fun from(o: JSONObject?): RadioManifest {
            if (o == null || !o.optBoolean("on")) return RadioManifest()
            val langs = o.optJSONObject("langs")
            val songs = o.optJSONObject("songs")
            return RadioManifest(
                on = true,
                chime = if (o.isNull("chime")) "" else o.optString("chime"),
                // In the website's order: the first one is for a song in another language.
                langs = langs?.keys()?.asSequence()?.associateWith { k ->
                    val s = langs.getJSONObject(k)
                    RadioSays(list(s.optJSONArray("ident")), map(s.optJSONObject("hello")),
                        map(s.optJSONObject("time")), map(s.optJSONObject("sky")),
                        map(s.optJSONObject("temp")), list(s.optJSONArray("next")))
                }.orEmpty(),
                messages = list(o.optJSONArray("messages")),
                songs = songs?.keys()?.asSequence()?.associateWith { k ->
                    val s = songs.getJSONObject(k)
                    RadioSong(s.optString("lang"), s.optString("out"), s.optString("next"))
                }.orEmpty(),
            )
        }
    }
}

/** How often each thing is said, from the website's settings (as static/radio.js DEFAULTS). */
data class RadioRules(
    val name: String = "Dorna Radio",
    val messageEvery: Int = 3,
    val identEvery: Int = 2,
    val timeEvery: Int = 3,
    val weatherEvery: Int = 6,
    val singerVolume: Int = 100, // percent of the original
    val talkAfter: Double = 1.5, // seconds after the last word sung
    val musicLevel: Int = 22, // percent, under the presenter
    val chime: Boolean = true,
) {
    companion object {
        fun from(settings: JSONObject?): RadioRules {
            val d = RadioRules()
            if (settings == null) return d
            return RadioRules(
                settings.optString("radio_name").ifBlank { d.name },
                settings.optInt("radio_message_every", d.messageEvery),
                settings.optInt("radio_ident_every", d.identEvery),
                settings.optInt("radio_time_every", d.timeEvery),
                settings.optInt("radio_weather_every", d.weatherEvery),
                settings.optInt("radio_singer_volume", d.singerVolume).coerceIn(0, 100),
                settings.optDouble("radio_talk_after", d.talkAfter),
                settings.optInt("radio_music_level", d.musicLevel).coerceIn(0, 100),
                settings.optBoolean("radio_chime", d.chime),
            )
        }
    }
}

/** The weather where the phone is (the website's /weather). */
data class RadioWeather(val sky: String, val temp: Int)

/** What is said between two songs: static/radio.js breakClips, the same rules. */
object RadioPlan {
    private fun due(every: Int, n: Int) = every > 0 && n % every == 0

    private fun partOfDay(hour: Int) = when {
        hour < 5 -> "night"
        hour < 11 -> "morning"
        hour < 14 -> "noon"
        hour < 18 -> "afternoon"
        else -> "evening"
    }

    /** The clip for the time, to the nearest five minutes ("7:05"). */
    fun timeClip(hour: Int, minute: Int): String {
        val five = Math.round((hour * 60 + minute) / 5.0).toInt() * 5 % 1440
        val h = (five / 60) % 12
        return "${if (h == 0) 12 else h}:${(five % 60).toString().padStart(2, '0')}"
    }

    fun weatherDue(n: Int, rules: RadioRules) = due(rules.weatherEvery, n + 1)

    /** The clips between [song] and [next] (ids), one after another. n: the breaks so far, from 0. */
    fun clips(n: Int, song: String, next: String?, radio: RadioManifest, rules: RadioRules,
              hour: Int, minute: Int, weather: RadioWeather? = null, random: Random = Random.Default): List<RadioClip> {
        val of = radio.songs[song] ?: RadioSong()
        val to = next?.let { radio.songs[it] } ?: RadioSong()
        val says = radio.langs[of.lang] ?: radio.langs.values.firstOrNull()
        if (!radio.on || says == null) return emptyList()
        fun one(list: List<String>) = if (list.isEmpty()) null else list[random.nextInt(list.size)]
        val before = mutableListOf<RadioClip>()
        val after = mutableListOf<RadioClip>()
        if (of.out.isNotEmpty()) before += RadioClip("out", of.out)
        fun add(what: String, clip: String?) { if (!clip.isNullOrEmpty()) after += RadioClip(what, clip) }
        // The station at the first break (with a greeting), and when there is nothing else to say.
        if (n == 0) add("ident", says.hello[partOfDay(hour)] ?: one(says.ident))
        else if (due(rules.identEvery, n)) add("ident", one(says.ident))
        if (due(rules.timeEvery, n + 1)) add("time", says.time[timeClip(hour, minute)])
        if (weather != null && due(rules.weatherEvery, n + 1)) {
            add("weather", says.sky[weather.sky])
            add("weather", says.temp[weather.temp.toString()])
        }
        if (radio.messages.isNotEmpty() && due(rules.messageEvery, n + 1)) {
            val i = Math.round((n + 1).toDouble() / rules.messageEvery).toInt() - 1
            add("message", radio.messages[i % radio.messages.size])
        }
        if (before.isEmpty() && after.isEmpty()) add("ident", one(says.ident))
        if (to.next.isNotEmpty()) add("next", to.next)
        else if (next != null && after.all { it.what == "ident" } && of.out.isEmpty()) add("next", one(says.next))
        val all = (before + after).toMutableList()
        val ident = all.indexOfFirst { it.what == "ident" }
        if (ident >= 0 && rules.chime && radio.chime.isNotEmpty()) all.add(ident, RadioClip("chime", radio.chime))
        return all
    }
}
