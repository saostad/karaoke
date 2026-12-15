package com.karaoke.tv

import android.media.AudioDeviceInfo
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MicRecorderTest {
    @Test fun headsetMustActuallyBeTheRecordingInput() {
        val phone = AudioDeviceInfo.TYPE_BUILTIN_MIC
        val music = AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
        for (mic in listOf(AudioDeviceInfo.TYPE_BLUETOOTH_SCO, AudioDeviceInfo.TYPE_BLE_HEADSET)) {
            assertFalse(MicRecorder.inputReady(true, null, mic))
            assertFalse(MicRecorder.inputReady(true, phone, mic))
            assertFalse(MicRecorder.inputReady(true, mic, music))
            assertFalse(MicRecorder.inputReady(true, mic, null))
            assertTrue(MicRecorder.inputReady(true, mic, mic))
            assertFalse(MicRecorder.inputReady(false, mic, mic))
            assertEquals("Bluetooth mic", MicRecorder.micLabel(mic))
        }
        assertFalse(MicRecorder.inputReady(true, music, music))
        assertTrue(MicRecorder.inputReady(false, phone, null))
        assertTrue(MicRecorder.inputReady(false, AudioDeviceInfo.TYPE_WIRED_HEADSET, null))
        assertEquals("Phone mic", MicRecorder.micLabel(phone))
    }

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
