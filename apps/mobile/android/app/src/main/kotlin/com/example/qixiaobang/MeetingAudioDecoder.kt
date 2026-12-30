package com.example.qixiaobang

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.os.Build
import android.os.SystemClock
import com.example.qixiaobang.AudioImport.fail
import com.example.qixiaobang.AudioImport.limit
import com.example.qixiaobang.AudioImport.valid
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer

/** 只解码已经限长、复制到本次私有暂存区的普通文件。提取器只接收文件描述符，
 * 不解析外部地址，不申请 DRM 会话，不创建播放器。所有操作在单次工作线程内完成。
 */
internal class MeetingAudioDecoder(private val check: () -> Unit) {
    fun decode(file: File, append: (ByteArray, Int) -> Unit) {
        val plan = AudioImportFormat(file, check).inspect()
        RandomAccessFile(file, "r").use { input ->
            if (plan.mime == "audio/raw") {
                input.seek(plan.offset)
                val pcm = AudioImport.Pcm(plan.rate, plan.channels, append, check)
                val buffer = ByteArray(64 * 1024)
                var left = plan.bytes
                while (left > 0) {
                    val n = minOf(buffer.size.toLong(), left).toInt()
                    input.readFully(buffer, 0, n)
                    pcm.accept(ByteBuffer.wrap(buffer, 0, n))
                    left -= n
                }
                valid(pcm.durationUs == plan.durationUs)
                pcm.finish()
                return
            }

            val extractor = MediaExtractor()
            try {
                extractor.setDataSource(input.fd)
                valid(extractor.trackCount == 1 && extractor.drmInitData == null)
                val format = extractor.getTrackFormat(0)
                valid(format.getString(MediaFormat.KEY_MIME) == plan.mime)
                valid(!format.containsKey("crypto-key") && !format.containsKey("crypto-mode"))
                val rate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                val channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                if (rate !in 8000..192000 || channels !in 1..2) fail(AudioImport.UNSUPPORTED)
                if (format.containsKey(MediaFormat.KEY_MAX_INPUT_SIZE)) {
                    valid(format.getInteger(MediaFormat.KEY_MAX_INPUT_SIZE) in 1..1_048_576)
                }
                val duration = if (format.containsKey(MediaFormat.KEY_DURATION))
                    format.getLong(MediaFormat.KEY_DURATION) else 0L
                if (plan.durationUs == 0L) {
                    valid(duration > 0)
                    limit(duration <= AudioImport.MAX_US)
                }
                extractor.selectTrack(0)
                check()
                val codec = try { MediaCodec.createDecoderByType(plan.mime) }
                    catch (_: Exception) { fail(AudioImport.UNSUPPORTED) }
                try {
                    codec.configure(format, null, null, 0)
                    codec.start()
                    drain(extractor, codec, plan, duration, append)
                } finally { codec.release() }
            } finally { extractor.release() }
        }
    }

    private fun drain(extractor: MediaExtractor, codec: MediaCodec, plan: AudioImportFormat.Plan,
                      duration: Long, append: (ByteArray, Int) -> Unit) {
        val info = MediaCodec.BufferInfo()
        var inputEnd = false
        var outputEnd = false
        var packets = 0
        var encoded = 0L
        var rate = 0
        var channels = 0
        var pcm: AudioImport.Pcm? = null
        var lastProgress = SystemClock.elapsedRealtime()
        var previousTime = -1L
        // 输入、输出都用短轮询。送入 EOS 后仍需排空解码器，禁止把最后一次输入当成完成。
        while (!outputEnd) {
            check()
            if (SystemClock.elapsedRealtime() - lastProgress > 15_000L) fail(AudioImport.TIMEOUT)
            var fed = false
            if (!inputEnd) {
                val slot = codec.dequeueInputBuffer(2_000L)
                if (slot >= 0) {
                    if (extractor.sampleTrackIndex < 0) {
                        codec.queueInputBuffer(slot, 0, 0, 0L, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                        inputEnd = true
                    } else {
                        valid(extractor.sampleTrackIndex == 0 && packets < plan.packets)
                        valid(extractor.sampleFlags and MediaExtractor.SAMPLE_FLAG_ENCRYPTED == 0)
                        val time = extractor.sampleTime
                        valid(time >= 0 && time >= previousTime)
                        previousTime = time
                        val buffer = codec.getInputBuffer(slot) ?: fail()
                        buffer.clear()
                        val expected = if (Build.VERSION.SDK_INT >= 28) extractor.sampleSize else -1L
                        if (expected >= 0) valid(expected in 1L..minOf(1_048_576, buffer.capacity()).toLong())
                        val n = extractor.readSampleData(buffer, 0)
                        valid(n in 1..minOf(1_048_576, buffer.capacity()) && (expected < 0 || n.toLong() == expected))
                        encoded += n
                        limit(encoded <= AudioImport.MAX_INPUT)
                        codec.queueInputBuffer(slot, 0, n, time, 0)
                        packets++
                        extractor.advance()
                    }
                    fed = true
                    lastProgress = SystemClock.elapsedRealtime()
                }
            }

            val out = codec.dequeueOutputBuffer(info, if (fed) 0L else 3_000L)
            if (out == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED || out >= 0 && pcm == null) {
                val format = codec.outputFormat
                val nextRate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                val nextChannels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                valid(format.getString(MediaFormat.KEY_MIME) == "audio/raw")
                if (format.containsKey(MediaFormat.KEY_PCM_ENCODING) &&
                    format.getInteger(MediaFormat.KEY_PCM_ENCODING) != AudioFormat.ENCODING_PCM_16BIT) {
                    fail(AudioImport.UNSUPPORTED)
                }
                if (pcm != null) valid(rate == nextRate && channels == nextChannels)
                else {
                    rate = nextRate
                    channels = nextChannels
                    pcm = AudioImport.Pcm(rate, channels, append, check)
                }
            }
            if (out < 0) continue
            try {
                valid(info.size in 0..1_048_576)
                if (info.size > 0 && info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0) {
                    val data = codec.getOutputBuffer(out) ?: fail()
                    valid(info.offset in 0..(data.capacity() - info.size))
                    data.limit(info.offset + info.size)
                    data.position(info.offset)
                    pcm!!.accept(data)
                    lastProgress = SystemClock.elapsedRealtime()
                }
                outputEnd = info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
            } finally { codec.releaseOutputBuffer(out, false) }
        }
        val decoded = pcm ?: fail()
        plan.verify(inputEnd, outputEnd, packets, encoded, duration, decoded.durationUs, rate)
        decoded.finish()
    }
}
