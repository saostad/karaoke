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
