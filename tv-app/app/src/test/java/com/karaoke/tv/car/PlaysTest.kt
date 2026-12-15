package com.karaoke.tv.car

import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Songs played in the car count in the Library's play counts (Plays.kt). */
class PlaysTest {
    @Test fun aSongCountsOnceAfterThirtySecondsOfPlaying() {
        val c = PlayCounter(30_000L)
        assertNull(c.tick("ab12", true, 20_000L, 200_000L))
        assertNull(c.tick("ab12", false, 60_000L, 200_000L)) // paused: doesn't count
        assertEquals("ab12", c.tick("ab12", true, 10_000L, 200_000L))
        assertNull(c.tick("ab12", true, 60_000L, 200_000L)) // once
        c.restart("ab12") // played again
        assertNull(c.tick("ab12", true, 29_000L, 200_000L))
        assertNull(c.tick("cd34", true, 29_000L, 200_000L)) // another song starts from 0
        assertEquals("cd34", c.tick("cd34", true, 1_000L, 200_000L))
        assertEquals("ef56", PlayCounter(30_000L).tick("ef56", true, 9_000L, 10_000L)) // short song: to its end
        val slept = PlayCounter(90_000L)
        assertNull(slept.tick("ef56", true, 10L * 60_000L, -1L)) // a long gap counts as 65 s at most
    }

    @Test fun playsWaitOnThePhoneUntilTheWebsiteTakesThem() {
        var kept: String? = null
        val box = PlaysOutbox({ kept }, { kept = it }, most = 3)
        box.add("ab12", 1L); box.add("cd34", 2L); box.add("ef56", 3L); box.add("gh78", 4L)
        assertEquals(listOf("cd34", "ef56", "gh78"), box.waiting().map { it.songId }) // the oldest go past `most`
        val sent = mutableListOf<String>()
        var online = false
        val sender = PlaySender { site, id, at ->
            if (!online) throw IOException("no internet")
            sent += "$site $id $at"
            if (id == "ef56") 404 else 201
        }
        assertEquals(0, box.send(SITE, sender))
        assertEquals(3, box.waiting().size)
        online = true
        assertEquals(2, box.send(SITE, sender))
        assertEquals(listOf("$SITE cd34 2", "$SITE ef56 3", "$SITE gh78 4"), sent)
        assertEquals(emptyList<PlaysOutbox.Play>(), box.waiting()) // the one it no longer has is dropped too
        box.add("ab12", 5L)
        assertEquals(0, box.send(SITE) { _, _, _ -> 503 }) // the website is down: kept
        assertEquals(1, box.waiting().size)
    }

    private companion object { const val SITE = "https://karaoke.example" }
}
