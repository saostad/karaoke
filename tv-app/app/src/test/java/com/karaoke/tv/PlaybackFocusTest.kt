package com.karaoke.tv

import org.junit.Assert.*
import org.junit.Test

class PlaybackFocusTest {
    @Test fun callModeAloneStopsWebAudioAndRepeatedUpdatesCannotRestartIt() {
        val gate = PlaybackFocus()
        assertEquals("interrupt", gate.mode(true, playing = true))
        assertTrue(gate.blocked)
        assertNull(gate.mode(true, playing = false))
        assertEquals("resumeFocus", gate.mode(false, playing = false))
        assertNull(gate.mode(false, playing = false))
    }

    @Test fun bothSignalsMustClearInEitherOrder() {
        for (modeFirst in listOf(false, true)) {
            val gate = PlaybackFocus()
            assertEquals("interrupt", gate.focus(false, true))
            assertNull(gate.mode(true, false))
            if (modeFirst) {
                assertNull(gate.mode(false, false))
                assertEquals("resumeFocus", gate.focus(true, false))
            } else {
                assertNull(gate.focus(true, false))
                assertEquals("resumeFocus", gate.mode(false, false))
            }
            assertFalse(gate.blocked)
        }
    }

    @Test fun neverStartAfterAnExplicitStopOrAnAlreadyPausedSong() {
        val gate = PlaybackFocus()
        assertNull(gate.mode(true, false))
        assertNull(gate.mode(false, false))
        assertEquals("interrupt", gate.focus(false, true))
        gate.cancel()
        assertNull(gate.focus(true, false))
        assertFalse(gate.pending)
    }
}
