package com.karaoke.tv.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StemResumeTest {
    @Test fun focusReturnsWhilePlayWhenReadyNeverChanged() {
        val sync = StemResume()
        assertNull(sync.update("song", playing = true, interrupted = false, 10000))
        assertNull(sync.update("song", false, true, 20000))
        assertNull(sync.update("song", false, true, 20000))
        // Waiting for buffers never plays or seeks. Restore at the actual position once.
        assertNull(sync.update("song", false, false, 20000))
        assertEquals(20024L, sync.update("song", true, false, 20025))
        assertNull(sync.update("song", false, false, 20024))
        assertNull(sync.update("song", true, false, 20024))
    }

    @Test fun pauseWaitsForPlayAndNeverSeeksTheNextItemOrFirstStart() {
        val sync = StemResume()
        assertNull(sync.update("a", false, true, 11000))
        assertNull(sync.update("a", true, false, 11000))
        assertNull(sync.update("a", false, true, 12000))
        assertNull(sync.update("b", true, false, 24000))
        assertNull(sync.update("b", false, true, 26000))
        assertNull(sync.update("b", false, true, 26000))
        assertEquals(25999L, sync.update("b", true, false, 26000))
        assertNull(sync.update("b", false, true, 27000))
        assertNull(sync.update(null, false, false, 0))
        assertNull(sync.update("b", true, false, 27000))
    }
}
