package com.karaoke.tv

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class MicRecorderTest {
    @Test fun shortsPackToLittleEndianBytes() {
        val pcm = shortArrayOf(0, 16384, Short.MAX_VALUE, -16384, Short.MIN_VALUE)
        val out = ByteArray(pcm.size * 2)
        MicRecorder.shortsToLittleEndianBytes(pcm, pcm.size, out)
        assertArrayEquals(
            byteArrayOf(
                0x00, 0x00,
                0x00, 0x40,
                0xFF.toByte(), 0x7F,
                0x00, 0xC0.toByte(),
                0x00, 0x80.toByte(),
            ),
            out,
        )
    }

    @Test fun candidateRatesPutRequestedFirstThenStandardFallbacks() {
        assertEquals(listOf(44100, 48000), MicRecorder.candidateRates(44100))
        assertEquals(listOf(48000, 44100), MicRecorder.candidateRates(48000))
        assertEquals(listOf(32000, 48000, 44100), MicRecorder.candidateRates(32000))
        assertEquals(listOf(48000, 44100), MicRecorder.candidateRates(0))
    }
}
