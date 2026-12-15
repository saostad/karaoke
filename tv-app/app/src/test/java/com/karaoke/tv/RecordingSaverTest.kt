package com.karaoke.tv

import java.io.File
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RecordingSaverTest {
    @Test fun sanitizeFilenameRemovesIllegalCharsAndEnsuresWav() {
        assertEquals("My Song - my recording.wav", RecordingSaver.sanitizeFilename("My Song - my recording.wav"))
        assertEquals("A B C.wav", RecordingSaver.sanitizeFilename("A/B:C?*\"<>|"))
        assertEquals("Karaoke recording.wav", RecordingSaver.sanitizeFilename("   ...   "))
        assertEquals("Voice.wav", RecordingSaver.sanitizeFilename("Voice"))
    }

    @Test fun mimeTypeFollowsTheExtension() {
        assertEquals("audio/mp4", RecordingSaver.mimeType("Song - my recording.m4a"))
        assertEquals("audio/wav", RecordingSaver.mimeType("Song - my recording.wav"))
    }

    @Test fun wavHeaderIsRead() {
        val file = File.createTempFile("karaoke-wav", ".wav")
        try {
            // RIFF, a LIST chunk before fmt (as some programs write), then 4 frames of stereo.
            val b = java.nio.ByteBuffer.allocate(12 + 8 + 4 + 8 + 16 + 8 + 16).order(java.nio.ByteOrder.LITTLE_ENDIAN)
            b.put("RIFF".toByteArray()).putInt(b.capacity() - 8).put("WAVE".toByteArray())
            b.put("LIST".toByteArray()).putInt(4).put("INFO".toByteArray())
            b.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(2).putInt(48000).putInt(48000 * 4).putShort(4).putShort(16)
            b.put("data".toByteArray()).putInt(16)
            file.writeBytes(b.array())
            assertEquals(M4aEncoder.Wav(48000, 2, 56, 16), M4aEncoder.readHeader(file))
        } finally {
            file.delete()
        }
    }

    @Test fun chunkedWriteJoinsBytesAndCancelRemovesTempFile() {
        val dir = File(System.getProperty("java.io.tmpdir"), "karaoke-rec-test-${System.nanoTime()}")
        dir.mkdirs()
        try {
            val saver = RecordingSaver()
            val id = saver.begin(dir, "Song: 1")
            saver.writeBytes(id, byteArrayOf(1, 2, 3))
            saver.writeBytes(id, byteArrayOf(4, 5))
            val (file, name) = saver.finishToFile(id)
            assertEquals("Song 1.wav", name)
            assertTrue(file.isFile)
            assertArrayEquals(byteArrayOf(1, 2, 3, 4, 5), file.readBytes())
            file.delete()

            val cancelled = saver.begin(dir, "Cancel me")
            saver.writeBytes(cancelled, byteArrayOf(9, 9))
            saver.cancel(cancelled)
            assertEquals(0, File(dir, "recordings").listFiles()?.size ?: 0)

            saver.cleanup(dir)
            assertFalse(File(dir, "recordings").exists())
        } finally {
            dir.deleteRecursively()
        }
    }
}
