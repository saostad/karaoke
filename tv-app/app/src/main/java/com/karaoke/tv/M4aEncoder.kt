package com.karaoke.tv

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import java.io.BufferedInputStream
import java.io.DataInputStream
import java.io.EOFException
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Makes a 16-bit WAV small: AAC in an .m4a (about a tenth of the size), with the phone's own
 * encoder (MediaCodec) and MediaMuxer. Nothing from outside the phone.
 */
object M4aEncoder {
    const val BITRATE = 128_000

    /** The WAV's sample rate and channels, and where its samples start and how many bytes. */
    data class Wav(val rate: Int, val channels: Int, val dataStart: Long, val dataBytes: Long)

    fun readHeader(wav: File): Wav {
        DataInputStream(BufferedInputStream(wav.inputStream())).use { input ->
            val head = ByteArray(12)
            input.readFully(head)
            if (String(head, 0, 4, Charsets.US_ASCII) != "RIFF" || String(head, 8, 4, Charsets.US_ASCII) != "WAVE") {
                throw IOException("Not a WAV file")
            }
            var at = 12L
            var rate = 0
            var channels = 0
            var bits = 0
            val chunk = ByteArray(8)
            while (true) {
                try { input.readFully(chunk) } catch (e: EOFException) { throw IOException("WAV without data") }
                at += 8
                val id = String(chunk, 0, 4, Charsets.US_ASCII)
                val size = ByteBuffer.wrap(chunk, 4, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong() and 0xffffffffL
                if (id == "data") {
                    if (rate == 0 || bits != 16) throw IOException("Only 16-bit WAV")
                    return Wav(rate, channels, at, minOf(size, wav.length() - at))
                }
                val body = ByteArray(size.toInt())
                input.readFully(body)
                at += size
                if (id == "fmt ") {
                    val b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
                    channels = b.getShort(2).toInt()
                    rate = b.getInt(4)
                    bits = b.getShort(14).toInt()
                }
                if (size % 2 == 1L) { input.skipBytes(1); at += 1 }
            }
        }
    }

    /** Writes `wav` as AAC into `out` (an .m4a). */
    fun encode(wav: File, out: File, bitrate: Int = BITRATE) {
        val info = readHeader(wav)
        val format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, info.rate, info.channels).apply {
            setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 64 * 1024)
        }
        val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
        var muxer: MediaMuxer? = null
        try {
            codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec.start()
            muxer = MediaMuxer(out.path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
            val frameBytes = 2 * info.channels
            val input = BufferedInputStream(wav.inputStream(), 256 * 1024)
            input.use {
                var skip = info.dataStart
                while (skip > 0) skip -= input.skip(skip).also { n -> if (n <= 0) throw IOException("Short WAV") }
                var left = info.dataBytes - info.dataBytes % frameBytes
                var samples = 0L
                var inputDone = false
                var track = -1
                val done = MediaCodec.BufferInfo()
                val scratch = ByteArray(64 * 1024)
                // Feed it while it takes, take out all it has; wait a little only when neither moved.
                var outputDone = false
                while (!outputDone) {
                    var moved = false
                    while (!inputDone) {
                        val i = codec.dequeueInputBuffer(0)
                        if (i < 0) break
                        moved = true
                        val buf = codec.getInputBuffer(i)!!
                        buf.clear()
                        val want = minOf(left, (minOf(buf.capacity(), scratch.size) / frameBytes * frameBytes).toLong()).toInt()
                        var got = 0
                        while (got < want) {
                            val n = input.read(scratch, got, want - got)
                            if (n < 0) break
                            got += n
                        }
                        got -= got % frameBytes
                        val time = samples * 1_000_000L / info.rate
                        if (got <= 0) {
                            codec.queueInputBuffer(i, 0, 0, time, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                            inputDone = true
                        } else {
                            buf.put(scratch, 0, got)
                            codec.queueInputBuffer(i, 0, got, time, 0)
                            samples += got / frameBytes
                            left -= got
                        }
                    }
                    while (true) {
                        val o = codec.dequeueOutputBuffer(done, if (moved) 0L else 2_000L)
                        if (o == MediaCodec.INFO_TRY_AGAIN_LATER) break
                        moved = true
                        if (o == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                            track = muxer.addTrack(codec.outputFormat)
                            muxer.start()
                        } else if (o >= 0) {
                            val buf = codec.getOutputBuffer(o)!!
                            if (done.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) done.size = 0
                            if (done.size > 0 && track >= 0) {
                                buf.position(done.offset).limit(done.offset + done.size)
                                muxer.writeSampleData(track, buf, done)
                            }
                            codec.releaseOutputBuffer(o, false)
                            if (done.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) { outputDone = true; break }
                        }
                    }
                }
                if (track < 0) throw IOException("The encoder gave nothing")
            }
        } finally {
            try { codec.stop() } catch (_: Exception) {}
            codec.release()
            try { muxer?.stop() } catch (_: Exception) {}
            try { muxer?.release() } catch (_: Exception) {}
        }
    }
}
