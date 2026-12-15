package com.karaoke.tv

import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Base64
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * Receives a WAV recording in chunks from the WebView and saves it, made small (an .m4a, see
 * M4aEncoder), into the phone's Downloads folder (Android 10+ via MediaStore, zero storage
 * permissions needed; older Androids hand the finished temp file to ACTION_CREATE_DOCUMENT).
 */
class RecordingSaver {
    companion object {
        private const val SUBDIR = "recordings"

        fun mimeType(filename: String): String =
            if (filename.endsWith(".m4a", ignoreCase = true)) "audio/mp4" else "audio/wav"

        /** Cleans a song-based filename for Android storage and ensures a .wav extension. */
        fun sanitizeFilename(name: String): String {
            val cleaned = name
                .replace(Regex("""[\\/:*?"<>|\r\n\t]+"""), " ")
                .replace(Regex("""\s+"""), " ")
                .trim()
                .trim('.')
            if (cleaned.isEmpty()) return "Karaoke recording.wav"
            return if (cleaned.endsWith(".wav", ignoreCase = true)) cleaned else "$cleaned.wav"
        }
    }

    private data class Session(
        val file: File,
        val filename: String,
        val out: BufferedOutputStream,
    )

    private val sessions = ConcurrentHashMap<String, Session>()

    fun begin(cacheDir: File, filename: String): String {
        val dir = File(cacheDir, SUBDIR).apply { mkdirs() }
        val id = UUID.randomUUID().toString()
        val file = File(dir, "$id.wav")
        val out = BufferedOutputStream(FileOutputStream(file))
        sessions[id] = Session(file, sanitizeFilename(filename), out)
        return id
    }

    fun writeBase64(id: String, base64: String) {
        writeBytes(id, Base64.decode(base64, Base64.DEFAULT))
    }

    fun writeBytes(id: String, bytes: ByteArray) {
        val session = sessions[id] ?: throw IllegalStateException("Unknown recording session")
        synchronized(session) { session.out.write(bytes) }
    }

    /**
     * The finished WAV made small, as an .m4a (AAC) next to it: (that file, its name). If the
     * phone can't, the WAV as it is.
     */
    fun shrink(wav: File, filename: String): Pair<File, String> {
        if (!filename.endsWith(".wav", ignoreCase = true)) return Pair(wav, filename)
        val m4a = File(wav.parentFile, wav.nameWithoutExtension + ".m4a")
        return try {
            M4aEncoder.encode(wav, m4a)
            wav.delete()
            Pair(m4a, filename.dropLast(4) + ".m4a")
        } catch (e: Exception) {
            android.util.Log.w("RecordingSaver", "could not make an m4a, keeping the WAV", e)
            m4a.delete()
            Pair(wav, filename)
        }
    }

    /** Closes the staging file and returns (tempFile, sanitizedFilename). */
    fun finishToFile(id: String): Pair<File, String> {
        val session = sessions.remove(id) ?: throw IllegalStateException("Unknown recording session")
        synchronized(session) {
            session.out.flush()
            session.out.close()
        }
        return Pair(session.file, session.filename)
    }

    fun cancel(id: String) {
        val session = sessions.remove(id) ?: return
        synchronized(session) {
            try { session.out.close() } catch (_: IOException) {}
        }
        session.file.delete()
    }

    /**
     * Copies `tempFile` directly into the public Downloads folder on Android 10+ (API 29+) and
     * deletes `tempFile`. Returns false on older Androids so the Activity can prompt with SAF.
     */
    fun saveToDownloads(context: Context, tempFile: File, filename: String): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return false
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, filename)
            put(MediaStore.MediaColumns.MIME_TYPE, mimeType(filename))
            put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IOException("Could not create a file in Downloads")
        try {
            resolver.openOutputStream(uri)?.use { out ->
                tempFile.inputStream().use { it.copyTo(out) }
            } ?: throw IOException("Could not open Downloads file for writing")
            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            return true
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            throw e
        } finally {
            tempFile.delete()
        }
    }

    /** Closes any open sessions and removes leftover temp files. */
    fun cleanup(cacheDir: File) {
        for (id in sessions.keys.toList()) cancel(id)
        File(cacheDir, SUBDIR).deleteRecursively()
    }
}
