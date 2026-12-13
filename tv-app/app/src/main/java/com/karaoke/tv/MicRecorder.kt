package com.karaoke.tv

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.os.Process
import android.util.Base64
import android.util.Log
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Captures the phone's microphone natively for the WebView player.
 *
 * The Android app opens the Karaoke server over plain HTTP on the home network, where WebView
 * withholds navigator.mediaDevices. Recording with AudioRecord here and streaming 16-bit PCM
 * chunks to the page lets the phone use the same VoiceTake, preview player, voice effects and
 * WAV export as the computer and web player.
 */
class MicRecorder(
    private val onStarted: (sampleRate: Int, latencyMs: Int) -> Unit,
    private val onChunk: (sampleIndex: Long, base64Pcm16: String) -> Unit,
    private val onStopped: () -> Unit,
    private val onError: (reason: String) -> Unit,
) {
    companion object {
        private const val LOG = "KaraokeMic"
        const val CHUNK_SAMPLES = 4096

        /** Packs `count` signed 16-bit PCM samples into little-endian bytes for JS decoding. */
        fun shortsToLittleEndianBytes(pcm: ShortArray, count: Int, out: ByteArray) {
            for (i in 0 until count) {
                val s = pcm[i].toInt()
                out[i * 2] = (s and 0xff).toByte()
                out[i * 2 + 1] = ((s ushr 8) and 0xff).toByte()
            }
        }

        /** Candidate sample rates to try: requested first, then standard Android hardware rates. */
        fun candidateRates(requested: Int): List<Int> =
            listOf(requested, 48000, 44100).filter { it in 8000..96000 }.distinct()
    }

    private val lock = Any()
    private val running = AtomicBoolean(false)
    @Volatile private var activeRecord: AudioRecord? = null
    private var readerThread: Thread? = null

    /**
     * Starts recording at `requestedRate` (or the nearest supported rate).
     * Caller must hold Manifest.permission.RECORD_AUDIO.
     */
    @SuppressLint("MissingPermission")
    fun start(requestedRate: Int, echoCancel: Boolean) {
        val prev = synchronized(lock) {
            if (running.get()) return
            readerThread
        }
        try { prev?.join(500) } catch (_: InterruptedException) {}

        val opened = openRecord(requestedRate)
        if (opened == null) {
            onError("Could not open the microphone on this phone.")
            return
        }
        val (rec, rate, minBufBytes) = opened
        val aec = if (echoCancel) attachEchoCanceler(rec.audioSessionId) else null

        try {
            rec.startRecording()
        } catch (e: IllegalStateException) {
            Log.e(LOG, "startRecording failed", e)
            releaseQuietly(aec)
            rec.release()
            onError("The microphone is busy or unavailable.")
            return
        }
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
            Log.e(LOG, "AudioRecord did not enter RECORDSTATE_RECORDING")
            releaseQuietly(aec)
            rec.release()
            onError("The microphone could not start recording.")
            return
        }

        val latencyMs = ((minBufBytes / 2.0) / rate * 1000.0).toInt().coerceIn(20, 150)
        synchronized(lock) {
            activeRecord = rec
            running.set(true)
        }
        onStarted(rate, latencyMs)

        val worker = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO)
            val pcm = ShortArray(CHUNK_SAMPLES)
            val bytes = ByteArray(CHUNK_SAMPLES * 2)
            var sampleIndex = 0L
            try {
                while (running.get()) {
                    val n = rec.read(pcm, 0, pcm.size)
                    if (n > 0) {
                        shortsToLittleEndianBytes(pcm, n, bytes)
                        val b64 = Base64.encodeToString(bytes, 0, n * 2, Base64.NO_WRAP)
                        onChunk(sampleIndex, b64)
                        sampleIndex += n
                    } else if (n < 0) {
                        if (running.get()) Log.w(LOG, "AudioRecord.read returned $n")
                        break
                    }
                }
            } catch (e: Exception) {
                if (running.get()) Log.e(LOG, "recording loop failed", e)
            } finally {
                running.set(false)
                synchronized(lock) {
                    if (activeRecord === rec) activeRecord = null
                }
                try { rec.stop() } catch (_: IllegalStateException) {}
                releaseQuietly(aec)
                rec.release()
                onStopped()
            }
        }, "karaoke-mic").apply { isDaemon = true }

        synchronized(lock) { readerThread = worker }
        worker.start()
    }

    /** Stops an active recording; `onStopped` fires once the reader thread has flushed and released. */
    fun stop() {
        running.set(false)
        val rec = synchronized(lock) { activeRecord }
        try { rec?.stop() } catch (_: IllegalStateException) {}
    }

    @SuppressLint("MissingPermission")
    private fun openRecord(requestedRate: Int): Triple<AudioRecord, Int, Int>? {
        for (rate in candidateRates(requestedRate)) {
            val minBuf = AudioRecord.getMinBufferSize(
                rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            if (minBuf <= 0) continue
            val bufBytes = maxOf(minBuf * 4, CHUNK_SAMPLES * 2 * 4)
            val rec = try {
                AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    rate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufBytes,
                )
            } catch (e: IllegalArgumentException) {
                Log.w(LOG, "AudioRecord rejected rate=$rate: ${e.message}")
                continue
            }
            if (rec.state == AudioRecord.STATE_INITIALIZED) {
                return Triple(rec, rate, minBuf)
            }
            rec.release()
        }
        return null
    }

    private fun attachEchoCanceler(audioSessionId: Int): AcousticEchoCanceler? {
        if (!AcousticEchoCanceler.isAvailable()) return null
        return try {
            AcousticEchoCanceler.create(audioSessionId)?.apply { enabled = true }
        } catch (e: Exception) {
            Log.w(LOG, "AcousticEchoCanceler unavailable: ${e.message}")
            null
        }
    }

    private fun releaseQuietly(aec: AcousticEchoCanceler?) {
        try { aec?.release() } catch (_: Exception) {}
    }
}
