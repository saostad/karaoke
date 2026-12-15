package com.karaoke.tv

import android.annotation.SuppressLint
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.os.Build
import android.os.Process
import android.os.SystemClock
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
    private val onStarted: (sampleRate: Int, latencyMs: Int, mic: String) -> Unit,
    private val onChunk: (sampleIndex: Long, base64Pcm16: String) -> Unit,
    private val onStopped: (reason: String) -> Unit,
    private val onError: (reason: String) -> Unit,
) {
    companion object {
        private const val LOG = "KaraokeMic"
        const val CHUNK_SAMPLES = 4096

        fun isHeadsetMic(type: Int?): Boolean =
            type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO || type == AudioDeviceInfo.TYPE_BLE_HEADSET

        fun inputReady(bluetooth: Boolean, inputType: Int?, communicationType: Int?): Boolean =
            inputType != null && if (bluetooth) {
                isHeadsetMic(inputType) && inputType == communicationType
            } else !isHeadsetMic(inputType)

        fun micLabel(type: Int): String = when {
            isHeadsetMic(type) -> "Bluetooth mic"
            type == AudioDeviceInfo.TYPE_BUILTIN_MIC -> "Phone mic"
            type == AudioDeviceInfo.TYPE_WIRED_HEADSET -> "Wired mic"
            type == AudioDeviceInfo.TYPE_USB_HEADSET || type == AudioDeviceInfo.TYPE_USB_DEVICE -> "USB mic"
            else -> "External mic"
        }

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

    // Only one session owns the communication route. Stop can also cancel a
    // pending Bluetooth connection, before the first sample reaches the player.
    private val running = AtomicBoolean(false)
    @Volatile private var activeRecord: AudioRecord? = null
    private var readerThread: Thread? = null

    @Synchronized
    fun start(audio: AudioManager, requestedRate: Int, echoCancel: Boolean, bluetooth: Boolean) {
        if (readerThread?.isAlive == true) {
            onError("The previous microphone session is still closing. Try again.")
            return
        }
        running.set(true)
        readerThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO)
            capture(audio, requestedRate, echoCancel, bluetooth)
        }, "karaoke-mic").apply { isDaemon = true; start() }
    }

    fun stop() {
        running.set(false)
        try { activeRecord?.stop() } catch (_: IllegalStateException) {}
    }

    @SuppressLint("MissingPermission")
    private fun capture(audio: AudioManager, requestedRate: Int, echoCancel: Boolean, bluetooth: Boolean) {
        var record: AudioRecord? = null
        var aec: AcousticEchoCanceler? = null
        var requested = false
        var started = false
        var failure = ""
        try {
            if (bluetooth) {
                requested = requestHeadset(audio)
                if (!requested) {
                    failure = "No Bluetooth microphone available. Enable calls for your headphones or choose Phone mic."
                    return
                }
            }
            val opened = openRecord(requestedRate)
            if (opened == null) {
                failure = "Could not open the microphone on this phone."
                return
            }
            val (rec, rate, minBufBytes) = opened
            record = rec
            val inputs = audio.getDevices(AudioManager.GET_DEVICES_INPUTS)
            val preferred = when {
                bluetooth -> inputs.firstOrNull { isHeadsetMic(it.type) }
                inputs.any { isHeadsetMic(it.type) } -> inputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_MIC }
                else -> null
            }
            // A preference isn't proof. Android can still route the capture to
            // the handset until the headset has finished switching profiles.
            if (preferred != null) rec.setPreferredDevice(preferred)
            if (echoCancel && !bluetooth) aec = attachEchoCanceler(rec.audioSessionId)
            if (!running.get()) return
            activeRecord = rec
            rec.startRecording()
            if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
                failure = "The microphone could not start recording."
                return
            }

            val latencyMs = ((minBufBytes / 2.0) / rate * 1000.0).toInt().coerceIn(20, 150)
            val pcm = ShortArray(CHUNK_SAMPLES)
            val bytes = ByteArray(CHUNK_SAMPLES * 2)
            val deadline = SystemClock.elapsedRealtime() + 6000
            var sampleIndex = 0L
            var inputId = -1
            while (running.get()) {
                val n = rec.read(pcm, 0, pcm.size)
                if (!running.get()) break
                if (n < 0) {
                    failure = "The microphone stopped sending audio."
                    break
                }
                val input = rec.routedDevice
                val route = if (bluetooth) headsetRoute(audio) else null
                if (!started) {
                    if (input == null || !inputReady(bluetooth, input.type, route)) {
                        if (SystemClock.elapsedRealtime() < deadline) continue
                        failure = if (bluetooth) "Could not connect the Bluetooth mic. Check the headphone call setting or choose Phone mic."
                            else "Could not confirm the microphone input."
                        break
                    }
                    inputId = input.id
                    started = true
                    val label = micLabel(input.type)
                    Log.i(LOG, "Verified input: $label")
                    onStarted(rate, latencyMs, label)
                    continue // discard the block spanning the switch, start the clock at the next sample
                }
                if (input?.id != inputId || !inputReady(bluetooth, input.type, route)) {
                    failure = "Microphone disconnected or changed. Recording stopped."
                    break
                }
                if (n > 0) {
                    shortsToLittleEndianBytes(pcm, n, bytes)
                    onChunk(sampleIndex, Base64.encodeToString(bytes, 0, n * 2, Base64.NO_WRAP))
                    sampleIndex += n
                }
            }
        } catch (e: Exception) {
            if (running.get()) {
                Log.e(LOG, "Microphone session failed", e)
                failure = if (bluetooth) "Bluetooth microphone unavailable. Reconnect it or choose Phone mic."
                    else "The microphone is busy or unavailable."
            }
        } finally {
            activeRecord = null
            try { record?.stop() } catch (_: IllegalStateException) {}
            releaseQuietly(aec)
            record?.release()
            if (requested) releaseHeadset(audio)
            running.set(false)
            if (started) onStopped(failure) else onError(failure.ifEmpty { "Recording cancelled." })
        }
    }

    @Suppress("DEPRECATION")
    private fun requestHeadset(audio: AudioManager): Boolean {
        if (Build.VERSION.SDK_INT >= 31) {
            val output = audio.availableCommunicationDevices.firstOrNull { isHeadsetMic(it.type) }
                ?: return false
            return audio.setCommunicationDevice(output)
        }
        if (!audio.isBluetoothScoAvailableOffCall) return false
        audio.startBluetoothSco()
        return true
    }

    @Suppress("DEPRECATION")
    private fun headsetRoute(audio: AudioManager): Int? =
        if (Build.VERSION.SDK_INT >= 31) audio.communicationDevice?.type
        else if (audio.isBluetoothScoOn) AudioDeviceInfo.TYPE_BLUETOOTH_SCO else null

    @Suppress("DEPRECATION")
    private fun releaseHeadset(audio: AudioManager) {
        try {
            if (Build.VERSION.SDK_INT >= 31) audio.clearCommunicationDevice()
            else audio.stopBluetoothSco()
        } catch (e: RuntimeException) {
            Log.w(LOG, "Could not release Bluetooth audio", e)
        }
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
