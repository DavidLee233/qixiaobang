package com.example.qixiaobang

import java.nio.ByteBuffer
import java.nio.ByteOrder

/** 纯内存 RIFF/PCM 边界，可在 JVM 合成测试中运行，不打开设备、路径或网络。
 * 录音固定 16 kHz/mono/PCM16；回听允许 8–192 kHz、mono/stereo 的 PCM16 WAV。
 * 文件大小、块边界、帧对齐和 byteRate 均自行核对，不信任扩展名或播放器估算时长。
 */
internal object MeetingWav {
    const val MAX_BYTES = 10 * 1024 * 1024
    const val MAX_DURATION_MS = 300_000L
    const val SAMPLE_RATE = 16_000
    const val MAX_PCM_BYTES = SAMPLE_RATE * 2 * 300

    data class Info(val durationMs: Long, val dataOffset: Int, val dataBytes: Int,
                    val sampleRate: Int, val channels: Int)
    class Failure(val code: String) : Exception(code)

    private fun invalid(): Nothing = throw Failure("invalid_audio")

    fun inspect(bytes: ByteArray): Info {
        if (bytes.size !in 44..MAX_BYTES) invalid()
        fun tag(at: Int, expected: String): Boolean = expected.indices.all {
            (bytes[at + it].toInt() and 255) == expected[it].code
        }
        fun u16(at: Int): Int = (bytes[at].toInt() and 255) or ((bytes[at + 1].toInt() and 255) shl 8)
        fun u32(at: Int): Long = (0..3).fold(0L) { result, i ->
            result or ((bytes[at + i].toLong() and 255L) shl (8 * i))
        }
        if (!tag(0, "RIFF") || !tag(8, "WAVE") || u32(4) + 8 != bytes.size.toLong()) invalid()
        var cursor = 12
        var format = false
        var dataOffset = -1
        var dataBytes = 0
        var rate = 0
        var channels = 0
        var alignment = 0
        while (cursor < bytes.size) {
            if (bytes.size - cursor < 8) invalid()
            val length = u32(cursor + 4)
            val start = cursor + 8
            val end = start.toLong() + length
            val padded = end + length % 2
            if (padded > bytes.size) invalid()
            when {
                tag(cursor, "fmt ") -> {
                    if (format || length < 16) invalid()
                    if (u16(start) != 1) throw Failure("unsupported")
                    channels = u16(start + 2)
                    val sampleRate = u32(start + 4)
                    val bits = u16(start + 14)
                    if (channels !in 1..2 || bits != 16 || sampleRate !in 8000L..192000L) {
                        throw Failure("unsupported")
                    }
                    rate = sampleRate.toInt()
                    alignment = channels * 2
                    if (u16(start + 12) != alignment || u32(start + 8) != sampleRate * alignment) invalid()
                    format = true
                }
                tag(cursor, "data") -> {
                    if (dataOffset >= 0 || length == 0L) invalid()
                    dataOffset = start
                    dataBytes = length.toInt()
                }
            }
            cursor = padded.toInt()
        }
        if (!format || dataOffset < 0 || dataBytes % alignment != 0) invalid()
        // 与 Dart/后端统一按完整 PCM 帧向上取整到毫秒，不因不足一毫秒而少报。
        // 上限已由输入字节数限定，Long 乘法不会溢出；不经浮点或播放器估算。
        val frames = dataBytes.toLong() / alignment
        val durationMs = (frames * 1000L + rate - 1L) / rate
        if (durationMs <= 0) invalid()
        return Info(durationMs, dataOffset, dataBytes, rate, channels)
    }

    /** 封口后才写可信长度；长度由写入线程实际成功写出的完整 PCM 帧确定。 */
    fun header(pcmBytes: Int): ByteArray {
        if (pcmBytes !in 2..MAX_PCM_BYTES || pcmBytes % 2 != 0) invalid()
        return ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN).apply {
            put("RIFF".toByteArray(Charsets.US_ASCII)); putInt(pcmBytes + 36)
            put("WAVEfmt ".toByteArray(Charsets.US_ASCII)); putInt(16)
            putShort(1); putShort(1); putInt(SAMPLE_RATE); putInt(SAMPLE_RATE * 2)
            putShort(2); putShort(16)
            put("data".toByteArray(Charsets.US_ASCII)); putInt(pcmBytes)
        }.array()
    }
}
