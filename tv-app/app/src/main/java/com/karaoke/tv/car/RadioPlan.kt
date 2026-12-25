package com.karaoke.tv.car

import org.json.JSONArray
import org.json.JSONObject
import kotlin.random.Random

/** One sound of a break: what it is ("out", "story", "occasion", "ident", "time", "weather", "message", "next",
 *  "chime") and its file on the website (radio/<clip>). */
data class RadioClip(val what: String, val clip: String)

/** Times on the original audio clock. Same smoothstep as fadeSong in static/radio.js. */
data class SongFade(val startMs: Long, val endMs: Long) {
    fun gain(atMs: Long): Float {
        val t = ((atMs - startMs).toDouble() / (endMs - startMs)).coerceIn(0.0, 1.0)
        return (1 - t * t * (3 - 2 * t)).toFloat()
    }
}

/** What the presenter can say in a language (catalog.json "radio" → "langs"): file names. */
data class RadioSays(
    val ident: List<String> = emptyList(),
    val hello: Map<String, String> = emptyMap(), // morning, noon, afternoon, evening, night
    val time: Map<String, String> = emptyMap(), // "7:05"
    val sky: Map<String, String> = emptyMap(), // "clear-day", "rain", …
    val temp: Map<String, String> = emptyMap(), // "-3", "21"
    val next: List<String> = emptyList(),
    val opening: String? = null,
    val occasions: Map<String, String> = emptyMap(),
    val openings: Map<String, String> = emptyMap(),
    val dialogues: List<String> = emptyList(),
    val duets: List<String> = emptyList(),
    val birthdays: Map<String, String> = emptyMap(),
    val fahrenheit: Map<String, String> = emptyMap(),
)

/** The same five local start hours and pools as the browser, computed by radio.schedule. */
data class RadioSlot(
    val part: String, val hour: Int, val ids: Set<String>,
    val copies: Map<String, String> = emptyMap(), val repeatGap: Int = 0,
    val heard: List<String> = emptyList(), // played last on any screen, newest first
) {
    fun recording(id: String) = copies[id] ?: id

    fun pool(songs: List<Kept>, whole: Boolean = false): List<Kept> {
        val kept = linkedMapOf<String, Kept>()
        for (song in songs) {
            val key = recording(song.id)
            if ((whole || key in ids) && (key !in kept || key == song.id)) kept[key] = song
        }
        return kept.values.toList()
    }

    /** The same programme and songs. What was heard changes with every catalog and needs no new queue. */
    fun sameSongs(other: RadioSlot?) = other != null && copy(heard = other.heard) == other

    /** Every song gets its turn, as stationQueue in static/app.js: those not heard lately on any screen
     *  in random order (this time of day's first), then the rest, the longest ago first. */
    fun queue(pool: List<Kept>, recent: List<String>, artistGap: Int, seed: Kept? = null,
              excluded: Set<String> = emptySet(), random: Random = Random.Default): List<Kept> {
        val ago = (recent.map(::recording).distinct().take(repeatGap) + heard).distinct()
            .withIndex().associate { it.value to it.index }
        val out = (excluded + listOfNotNull(seed?.id)).map(::recording).toSet()
        val (again, fresh) = pool.filter { recording(it.id) !in out }.partition { recording(it.id) in ago }
        val (now, other) = fresh.partition { recording(it.id) in ids }
        val first = CarDj.shuffleQueue(now, random, artistGap, listOfNotNull(seed))
        return first + CarDj.shuffleQueue(other, random, artistGap, listOfNotNull(seed) + first) +
            again.sortedByDescending { ago[recording(it.id)] }
    }

    companion object {
        fun read(slots: JSONArray?): List<RadioSlot> = List(slots?.length() ?: 0) { i ->
            val slot = slots!!.getJSONObject(i)
            val ids = slot.getJSONArray("ids")
            val copies = slot.optJSONObject("copies")
            val aliases = copies?.keys()?.asSequence()?.associateWith { copies.getString(it) }.orEmpty()
            RadioSlot(slot.getString("part"), slot.getInt("hour"),
                (0 until ids.length()).map { ids.getString(it) }.toSet(),
                aliases, slot.optInt("repeatGap").coerceAtLeast(0),
                slot.optJSONArray("heard").let { heard ->
                    List(heard?.length() ?: 0) { heard!!.getString(it) }
                })
        }

        fun at(slots: List<RadioSlot>, hour: Int) = slots.lastOrNull { it.hour <= hour } ?: slots.lastOrNull()
    }
}

/** A song's own sentences: its language, the one after it ("that was …") and before it ("now, …"). */
data class RadioSong(val lang: String = "", val out: String = "", val next: String = "",
                     val stories: List<String> = emptyList(), val music: List<LongRange>? = null,
                     val musicError: Boolean = false)

data class RadioSegment(val what: String, val id: Long, val start: Long, val end: Long, val clip: String) {
    val key get() = what + id
    fun eligible(now: Long, heard: Set<String>, ahead: Long = 0) =
        start <= now + ahead && now < end && key !in heard
}

/** The radio's sentences on the website (karaoke/radio.py manifest), as catalog.json lists them. */
data class RadioManifest(
    val on: Boolean = false,
    val chime: String = "",
    val langs: Map<String, RadioSays> = emptyMap(),
    val messages: List<String> = emptyList(),
    val songs: Map<String, RadioSong> = emptyMap(),
    val beds: List<String> = emptyList(),
    val segments: List<RadioSegment> = emptyList(),
    val listenerEvery: Int = 0,
    val endings: Map<String, String> = emptyMap(),
    val interludeEvery: Int = 0,
    val interludes: List<Pair<String, String>> = emptyList(),
    val days: Map<String, List<String>> = emptyMap(), // "2026-12-25": that day's occasions
) {
    fun dueSegment(n: Int, now: Long, heard: Set<String>, ahead: Long = 0): RadioSegment? {
        val available = segments.filter { it.eligible(now, heard, ahead) }
        return available.firstOrNull { it.what == "news" } ?:
            available.firstOrNull { it.what == "listener" && listenerEvery > 0 && (n + 1) % listenerEvery == 0 }
    }

    fun birthday(song: String?, month: Int): String? {
        val track = songs[song] ?: return null
        val wishes = langs[track.lang]?.birthdays ?: return null
        if (wishes["any"] != track.next) return null
        return wishes[month.toString()] ?: track.next
    }

    fun opening(song: String, part: String? = null, month: Int = 0): String? {
        val says = langs[songs[song]?.lang] ?: langs.values.firstOrNull() ?: return null
        return birthday(song, month) ?: says.openings[part] ?: says.opening
    }

    fun bed(n: Int): String? = if (beds.isEmpty()) null else beds[n % beds.size]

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
                        map(s.optJSONObject("temp")), list(s.optJSONArray("next")),
                        list(s.optJSONArray("opening")).firstOrNull(), map(s.optJSONObject("occasions")),
                        map(s.optJSONObject("openings")), list(s.optJSONArray("dialogues")),
                        list(s.optJSONArray("duets")), map(s.optJSONObject("birthdays")),
                        map(s.optJSONObject("fahrenheit")))
                }.orEmpty(),
                messages = list(o.optJSONArray("messages")),
                beds = list(o.optJSONArray("beds")),
                endings = map(o.optJSONObject("endings")),
                interludeEvery = o.optInt("interludeEvery", 0),
                interludes = o.optJSONArray("interludes")?.let { a ->
                    (0 until a.length()).map { i ->
                        val cut = a.getJSONObject(i)
                        cut.getString("song") to cut.getString("clip")
                    }
                }.orEmpty(),
                days = o.optJSONObject("days")?.let { d ->
                    d.keys().asSequence().associateWith { list(d.optJSONArray(it)) }
                }.orEmpty(),
                listenerEvery = o.optJSONObject("contact")?.optInt("every") ?: 0,
                segments = o.optJSONArray("segments")?.let { a ->
                    (0 until a.length()).mapNotNull { i ->
                        val x = a.optJSONObject(i) ?: return@mapNotNull null
                        RadioSegment(x.optString("what"), x.optLong("id"), x.optLong("start"),
                            x.optLong("end"), x.optString("clip")).takeIf {
                            it.id > 0 && it.start < it.end && it.clip.matches(Regex("[a-f0-9]{16}[.]mp3"))
                        }
                    }
                }.orEmpty(),
                songs = songs?.keys()?.asSequence()?.associateWith { k ->
                    val s = songs.getJSONObject(k)
                    val stories = s.optJSONArray("stories")
                    val clips = (0 until (stories?.length() ?: 0)).mapNotNull {
                        stories?.optJSONObject(it)?.optString("clip")?.takeIf(String::isNotBlank)
                    }
                    val music = s.optJSONArray("music")?.let { spans ->
                        List(spans.length()) { i ->
                            val span = spans.getJSONArray(i)
                            span.getLong(0) * 1000..span.getLong(1) * 1000
                        }
                    }
                    RadioSong(s.optString("lang"), s.optString("out"), s.optString("next"),
                        clips, music, s.optBoolean("musicError"))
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
    val preloadMs: Long = 90000, // prepare the break silently before the end
    val musicLevel: Int = 22, // percent, under the presenter
    val chime: Boolean = true,
    val storyChance: Int = 50,
    val gapMs: Long = 1600,
    val peak: Int = 65,
    val duckMs: Long = 700,
    val fadeMs: Long = 2400,
    val skipIntro: Boolean = false,
    val dialogueEvery: Int = 0,
    val occasionEvery: Int = 4,
) {
    companion object {
        fun from(settings: JSONObject?): RadioRules {
            val d = RadioRules()
            if (settings == null) return d
            fun ms(key: String, default: Long) =
                Math.round(settings.optDouble(key, default / 1000.0) * 1000).coerceAtLeast(0)
            return RadioRules(
                settings.optString("radio_name").ifBlank { d.name },
                settings.optInt("radio_message_every", d.messageEvery),
                settings.optInt("radio_ident_every", d.identEvery),
                settings.optInt("radio_time_every", d.timeEvery),
                settings.optInt("radio_weather_every", d.weatherEvery),
                settings.optInt("radio_singer_volume", d.singerVolume).coerceIn(0, 100),
                ms("radio_preload_seconds", d.preloadMs),
                settings.optInt("radio_music_level", d.musicLevel).coerceIn(0, 100),
                settings.optBoolean("radio_chime", d.chime),
                settings.optInt("radio_story_chance", d.storyChance).coerceIn(0, 100),
                ms("radio_music_gap", d.gapMs),
                settings.optInt("radio_music_peak", d.peak).coerceIn(0, 100),
                ms("radio_duck_seconds", d.duckMs).coerceAtLeast(1),
                ms("radio_fade_seconds", d.fadeMs).coerceAtLeast(1),
                settings.optBoolean("radio_skip_intro", d.skipIntro),
                settings.optInt("radio_dialogue_every", d.dialogueEvery),
                settings.optInt("radio_occasion_every", d.occasionEvery),
            )
        }
    }
}

/** The weather where the phone is (the website's /weather). */
data class RadioWeather(val sky: String, val temp: Int, val unit: String = "")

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

    /** Minute keys in current catalogs, five-minute keys in older ones. */
    fun timeClip(hour: Int, minute: Int, times: Map<String, String> = emptyMap()): String {
        val exact = "${(hour % 12).takeIf { it != 0 } ?: 12}:${minute.toString().padStart(2, '0')}"
        if (exact in times) return exact
        val five = Math.round((hour * 60 + minute) / 5.0).toInt() * 5 % 1440
        val h = (five / 60) % 12
        return "${if (h == 0) 12 else h}:${(five % 60).toString().padStart(2, '0')}"
    }

    /** The key in [RadioManifest.days], with the same digits in every phone language. */
    fun day(at: java.util.GregorianCalendar): String = String.format(java.util.Locale.ROOT, "%04d-%02d-%02d",
        at.get(java.util.Calendar.YEAR), at.get(java.util.Calendar.MONTH) + 1, at.get(java.util.Calendar.DAY_OF_MONTH))

    fun weatherDue(n: Int, rules: RadioRules) = due(rules.weatherEvery, n + 1)

    fun weatherClips(radio: RadioManifest, song: String, weather: RadioWeather): List<RadioClip> {
        val says = radio.langs[radio.songs[song]?.lang] ?: radio.langs.values.firstOrNull() ?: return emptyList()
        val key = weather.temp.toString()
        val local = if (weather.unit == "fahrenheit") says.fahrenheit[key] else null
        return listOfNotNull(says.sky[weather.sky], local ?: says.temp[key])
            .filter { it.isNotBlank() }.map { RadioClip("weather", it) }
    }

    /** The clips between [song] and [next] (ids), one after another. n: the breaks so far, from 0. */
    fun clips(n: Int, song: String, next: String?, radio: RadioManifest, rules: RadioRules,
              hour: Int, minute: Int, weather: RadioWeather? = null, random: Random = Random.Default,
              heard: Set<String> = emptySet(), opened: Boolean = false, date: String = "",
              part: String? = null, newSlot: Boolean = false, month: Int = 0): List<RadioClip> {
        val of = radio.songs[song] ?: RadioSong()
        val to = next?.let { radio.songs[it] } ?: RadioSong()
        val says = radio.langs[of.lang] ?: radio.langs.values.firstOrNull()
        if (!radio.on || says == null) return emptyList()
        fun one(list: List<String>) = if (list.isEmpty()) null else list[random.nextInt(list.size)]
        val before = mutableListOf<RadioClip>()
        val after = mutableListOf<RadioClip>()
        val stories = of.stories.filterNot(heard::contains)
        val wish = radio.birthday(next, month)
        val slot = wish == null && of.lang == "fa" && due(rules.dialogueEvery, n + 1)
        val duet = if (slot && !newSlot) one(says.duets.filterNot(heard::contains)) else null
        val dialogues = if (slot) says.dialogues.filterNot(heard::contains) else emptyList()
        // Each special day message once per session, in whichever language came first.
        val today = radio.days[date].orEmpty()
        fun told(key: String) = radio.langs.values.any { it.occasions[key] in heard }
        val greeting = if (today.any(::told) && !due(rules.occasionEvery, n + 1)) null
            else today.firstOrNull { it in says.occasions && !told(it) }?.let(says.occasions::get)
        if (greeting != null) {
            before += RadioClip("occasion", greeting)
        } else if (duet != null) {
            return listOf(RadioClip("duet", duet))
        } else if (dialogues.isNotEmpty()) {
            before += RadioClip("dialogue", dialogues.random(random))
        } else if (stories.isNotEmpty() && random.nextInt(100) < rules.storyChance) {
            before += RadioClip("story", stories.random(random))
        } else if (of.out.isNotEmpty()) before += RadioClip("out", of.out)
        fun add(what: String, clip: String?) { if (!clip.isNullOrEmpty()) after += RadioClip(what, clip) }
        // The station at the first break (with a greeting), and when there is nothing else to say.
        if (n == 0 || newSlot) {
            if (!opened || newSlot) add("ident", says.hello[part ?: partOfDay(hour)] ?: one(says.ident))
        } else if (due(rules.identEvery, n)) add("ident", one(says.ident))
        if (due(rules.timeEvery, n + 1)) add("time", says.time[timeClip(hour, minute, says.time)])
        if (weather != null && due(rules.weatherEvery, n + 1)) {
            after += weatherClips(radio, song, weather)
        }
        if (radio.messages.isNotEmpty() && due(rules.messageEvery, n + 1)) {
            val i = Math.round((n + 1).toDouble() / rules.messageEvery).toInt() - 1
            add("message", radio.messages[i % radio.messages.size])
        }
        if (before.isEmpty() && after.isEmpty() && !(opened && n == 0)) add("ident", one(says.ident))
        if (to.next.isNotEmpty()) add("next", wish ?: to.next)
        else if (next != null) add("next", one(radio.langs[to.lang]?.next ?: says.next))
        val all = (before + after).toMutableList()
        val ident = all.indexOfFirst { it.what == "ident" }
        val music = radio.bed(n)
        val closing = if (music != null) radio.endings[music] else radio.chime.takeIf { ident >= 0 }
        if (all.isNotEmpty() && rules.chime && !closing.isNullOrEmpty()) all.add(RadioClip("closing", closing))
        if (all.isNotEmpty() && radio.interludes.isNotEmpty() && due(radio.interludeEvery, n + 1)) {
            val turn = (n + 1) / radio.interludeEvery - 1
            val (source, name) = radio.interludes[turn % radio.interludes.size]
            if (source != song && source != next) {
                all.add(if (turn % 2 == 0) 0 else all.size, RadioClip("interlude", name))
            }
        }
        return all
    }
}

/** One item on the speech player's timeline. Pauses let the instrumental come up. */
data class RadioPart(val sound: Int?, val ms: Long)

/** Same envelope as radio.js. Follow the speech player's position, even across buffering. */
class RadioMix(private val rules: RadioRules, sounds: List<Pair<String, Long>>) {
    private val closing = sounds.indexOfLast { it.first == "closing" }
    private val excerpt = sounds.indexOfFirst { it.first == "interlude" }
    private val lastSpeech = sounds.indexOfLast { it.first != "interlude" }
    private val duck = if (excerpt == 0) 1 else 0
    val premixed = sounds.singleOrNull()?.first == "duet"
    val parts = buildList {
        if (premixed) {
            add(RadioPart(0, sounds.single().second))
            return@buildList
        }
        if (excerpt == 0) add(RadioPart(0, sounds.first().second))
        add(RadioPart(null, rules.duckMs))
        sounds.forEachIndexed { i, (what, ms) ->
            if (i == 0 && i == excerpt) return@forEachIndexed
            add(RadioPart(i, ms))
            if (i == closing || i == excerpt) return@forEachIndexed
            if (i + 1 == closing) {
                val lead = rules.fadeMs - sounds[closing].second
                if (lead > 0) add(RadioPart(null, lead))
            } else if (i == lastSpeech) add(RadioPart(null, rules.fadeMs))
            else if (what != "chime" && rules.gapMs > 0) add(RadioPart(null, rules.gapMs))
        }
    }
    val duration = parts.sumOf { it.ms }
    private val bedEnd = duration - if (excerpt > 0) sounds[excerpt].second else 0L

    fun startMs(index: Int): Long = parts.takeWhile { it.sound != index }.sumOf { it.ms }

    // Align the musical ending with the end of the presenter’s fade, even across loops.
    fun stationOffset(length: Long): Long = (length - bedEnd % length) % length

    fun bedStart(length: Long, spans: List<LongRange>? = null): Long {
        fun covers(at: Long) = spans == null || spans.any { at >= it.first && at + duration <= it.last }
        val middle = ((length - duration) / 2).coerceAtLeast(0)
        if (spans.isNullOrEmpty() || covers(middle)) return middle
        val best = spans.maxBy { it.last - it.first }
        return ((best.first + best.last - duration) / 2).coerceIn(0, (length - duration).coerceAtLeast(0))
    }

    fun gain(index: Int, position: Long): Float {
        val part = parts.getOrNull(index) ?: return 0f
        if (premixed || part.sound == excerpt) return 0f
        val low = rules.musicLevel / 100f
        val p = (position.toFloat() / part.ms).coerceIn(0f, 1f)
        if (part.sound == closing) return low * (1 - p)
        if (part.sound != null) return low
        if (index == duck) return low * p
        val high = rules.peak / 100f
        val end = if (index == parts.lastIndex || parts[index + 1].sound == excerpt) 0f else low
        return if (p < 0.5f) low + (high - low) * (p * 2) else high + (end - high) * (p * 2 - 1)
    }
}
