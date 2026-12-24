package com.karaoke.tv.car

import java.io.File
import java.nio.file.Files
import kotlin.random.Random
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Smart Mood DJ matching, artist spacing, shuffle, and surprise-mix unit tests. */
class CarDjTest {
    private val root: File = Files.createTempDirectory("car-dj").toFile()
    @After fun cleanUp() { root.deleteRecursively() }

    private fun song(
        id: String,
        artist: String,
        mood: Mood? = null,
        language: String = "Persian",
        duration: Double = 210.0,
    ) = Kept(id, "Song $id", artist, duration, gone = false, dir = File(root, id),
        pinned = false, language = language, mood = mood)

    @Test fun radioHandlesDifferentIdsForTheSameRecordingAndDefersRecentOnes() {
        val json = """[{"part":"noon","hour":11,"ids":["a","b","c","d"],
            "copies":{"other":"a"},"repeatGap":2}]"""
        val slot = RadioSlot.read(org.json.JSONArray(json)).single()
        val all = listOf(song("other", ""), song("a", "Moein"), song("b", "B"),
            song("c", "C"), song("d", "D"))
        val pool = slot.pool(all)
        assertEquals(listOf("a", "b", "c", "d"), pool.map { it.id })
        assertEquals(listOf("other"), slot.pool(all.take(1)).map { it.id })
        assertEquals("c", slot.queue(pool, listOf("other", "b"), 1, random = Random(1))
            .first { it.id != "d" }.id)
        val recent = listOf("other", "b")
        assertEquals(listOf("c", "d", "b", "a"), CarDj.djQueue(all[3], pool, recent,
            rotation = slot, random = Random(7)).map { it.id })
        assertTrue(CarDj.djQueue(all.first(), pool, recent, rotation = slot)
            .none { it.id == "a" })
    }

    @Test fun radioGivesEverySongATurnBeforeRepeatingWhatAnyScreenPlayed() {
        val slot = RadioSlot("noon", 11, setOf("a", "b", "c"), mapOf("copy" to "x"),
            repeatGap = 1, heard = listOf("a", "x", "e"))
        val all = listOf("a", "b", "c", "copy", "d", "e", "new").map { song(it, "Artist $it") }
        val pool = slot.pool(all, whole = true)
        repeat(20) { n ->
            // The phone's own last song is newer than the shared history. Songs of
            // other hours, new ones too, come before any repeat.
            val queue = slot.queue(pool, listOf("c", "b"), 1, random = Random(n)).map { it.id }
            assertEquals("b", queue.first())
            assertEquals(setOf("d", "new"), queue.subList(1, 3).toSet())
            assertEquals(listOf("e", "copy", "a", "c"), queue.drop(3))
        }
        assertEquals(listOf("d", "e"), CarDj.djQueue(all[1], pool, listOf("c"), count = 2,
            includeSeed = false, excludeIds = setOf("new"), rotation = slot).map { it.id })
        assertTrue(slot.sameSongs(slot.copy(heard = emptyList())))
        assertTrue(!slot.sameSongs(slot.copy(ids = setOf("a"))) && !slot.sameSongs(null))
    }

    @Test fun radioFirstChoiceIgnoresMoodAndSpacesSingers() {
        val slot = RadioSlot("noon", 11, (0 until 12).map { "$it" }.toSet())
        val pool = (0 until 12).map { song("$it", "Artist ${it % 6}", Mood(it * 8, 50, 20, 50, 50, 90, 50)) }
        val first = IntArray(12)
        val random = Random(4)
        repeat(6000) {
            val queue = slot.queue(pool, emptyList(), 3, random = random)
            first[queue.first().id.toInt()]++
            if (it < 50) for (i in 1..3) assertNotEquals(queue[0].artist, queue[i].artist)
        }
        assertTrue(first.toList().toString(), first.all { it in 400..600 })
    }

    @Test fun moodDistanceMatchesSimilarVibesAndRespectsLanguageAndOctaveTempo() {
        val party1 = song("p1", "Andy", Mood(81, 83, 22, 83, 72, 120, 89), duration = 215.0)
        val party2 = song("p2", "Sasy", Mood(80, 82, 23, 80, 82, 120, 81), duration = 205.0)
        val halfTimeParty = song("p3", "Mansour", Mood(81, 83, 20, 81, 85, 60, 75), duration = 210.0)
        val ballad = song("b1", "Shadmehr", Mood(52, 58, 14, 43, 77, 138, 5), duration = 290.0)
        val englishParty = song("e1", "Dua", Mood(80, 82, 23, 80, 82, 120, 81), language = "English", duration = 205.0)

        val dParty = CarDj.moodDistance(party1, party2)
        val dHalfTime = CarDj.moodDistance(party1, halfTimeParty)
        val dBallad = CarDj.moodDistance(party1, ballad)
        val dEnglish = CarDj.moodDistance(party1, englishParty)

        assertTrue("Party tracks should be much closer than acoustic ballads ($dParty vs $dBallad)", dParty < dBallad * 0.25)
        assertTrue("Half-time 60 BPM should match 120 BPM closely ($dHalfTime vs $dBallad)", dHalfTime < dBallad * 0.35)
        assertTrue("Same-language match should beat cross-language match ($dParty vs $dEnglish)", dParty < dEnglish)
    }

    @Test fun djQueueFlowsByMoodAndSeparatesArtists() {
        val calmA = song("c1", "Dariush", Mood(55, 60, 15, 45, 70, 80, 15))
        val calmB = song("c2", "Googoosh", Mood(58, 62, 16, 48, 75, 82, 20))
        val calmC = song("c3", "Hayedeh", Mood(56, 61, 17, 46, 72, 84, 18))
        val calmSameArtist = song("c4", "Dariush", Mood(55, 60, 15, 45, 70, 80, 15))
        val party1 = song("u1", "Andy", Mood(85, 86, 28, 86, 80, 128, 90))
        val party2 = song("u2", "Sasy", Mood(86, 85, 29, 85, 82, 130, 88))
        val all = listOf(calmA, calmB, calmC, calmSameArtist, party1, party2)

        val queue = CarDj.djQueue(calmA, all, topK = 1, artistGap = 2, random = Random(42))
        assertEquals("c1", queue[0].id)
        // Next track must be another calm artist (not Dariush back-to-back, and not a party track).
        assertNotEquals("Dariush", queue[1].artist)
        assertTrue("Calm tracks should come before party tracks: ${queue.map { it.id }}",
            queue.take(3).all { it.id.startsWith("c") })
    }

    @Test fun djQueueIncludeSeedFalseReturnsOnlyUpcomingTracks() {
        val s1 = song("s1", "A", Mood(70, 70, 20, 70, 70, 100, 50))
        val s2 = song("s2", "B", Mood(71, 70, 20, 70, 70, 102, 50))
        val s3 = song("s3", "C", Mood(72, 70, 20, 70, 70, 104, 50))
        val upcoming = CarDj.djQueue(s1, listOf(s1, s2, s3), includeSeed = false, random = Random(7))
        assertEquals(2, upcoming.size)
        assertTrue(upcoming.none { it.id == "s1" })
    }

    @Test fun shuffleAndSurpriseAvoidImmediateArtistRepeatsAndPreferFreshSongs() {
        val songs = listOf(
            song("a1", "Googoosh"), song("a2", "Googoosh"),
            song("b1", "Dariush"), song("b2", "Dariush"),
            song("c1", "Hayedeh"), song("c2", "Hayedeh"),
        )
        val shuffled = CarDj.shuffleQueue(songs, Random(123))
        assertEquals(songs.size, shuffled.size)
        assertEquals(songs.map { it.id }.toSet(), shuffled.map { it.id }.toSet())
        for (i in 1 until shuffled.size) {
            assertNotEquals("Adjacent shuffle songs shouldn't repeat artist: ${shuffled.map { it.artist }}",
                shuffled[i - 1].artist, shuffled[i].artist)
        }

        val surprise = CarDj.surpriseQueue(songs, recentIds = listOf("a1", "b1", "c1"), random = Random(9))
        assertEquals(setOf("a2", "b2", "c2"), surprise.take(3).map { it.id }.toSet())
    }
}
