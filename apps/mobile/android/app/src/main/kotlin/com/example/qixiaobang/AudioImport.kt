package com.example.qixiaobang

import java.io.File
import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** 不采用选择器提供的扩展名、路径或 MIME 作为证据。错误只用稳定码，不携带异常正文。 */
internal object AudioImport {
    const val MAX_INPUT = 100L * 1024 * 1024
    const val MAX_US = 7_200_000_000L
    const val TIMEOUT = "audio_import_timeout"
    const val INVALID = "audio_import_invalid"
    const val UNSUPPORTED = "audio_import_unsupported"
    fun fail(code: String = INVALID): Nothing = throw MeetingWav.Failure(code)
    fun valid(condition: Boolean) { if (!condition) fail() }
    fun limit(condition: Boolean) { if (!condition) fail("audio_import_limit") }

    /** 提供方可能不报告大小或低报大小。边读边计数，最多多探测一个字节，已知长度必须吻合。 */
    fun copy(input: InputStream, declared: Long, target: File, check: () -> Unit) {
        limit(declared <= MAX_INPUT)
        if (!target.createNewFile()) fail("draft_unavailable")
        target.outputStream().use { output ->
            val buffer = ByteArray(64 * 1024)
            var total = 0L
            while (true) {
                check()
                val size = input.read(buffer, 0, minOf(buffer.size.toLong(), MAX_INPUT + 1 - total).toInt())
                if (size < 0) break
                valid(size > 0)
                total += size
                limit(total <= MAX_INPUT)
                if (declared >= 0) valid(total <= declared)
                output.write(buffer, 0, size)
            }
            valid(total > 0 && (declared < 0 || total == declared))
        }
    }

    /** 系统解码后的交错有符号 PCM16。每个输入帧占 16000 个整数时间单位，每个输出
     * 帧占 rate 个单位；按重叠量加权混合，跨缓冲区保留相位，不逐块取整造成累计漂移。
     * 先限制源帧，再限制输出字节。每 100ms 才提交，避免小缓冲耗尽分段元数据限额。
     */
    class Pcm(
        private val rate: Int, private val channels: Int,
        private val append: (ByteArray, Int) -> Unit,
        private val check: () -> Unit,
    ) {
        init { if (rate !in 8000..192000 || channels !in 1..2) fail(UNSUPPORTED) }
        private val block = ByteArray(3200)
        private var used = 0
        private var weight = 0
        private var sum = 0L
        private var frames = 0L
        val durationUs get() = frames * 1_000_000L / rate

        fun accept(data: ByteBuffer) {
            check()
            valid(data.remaining() % (2 * channels) == 0)
            frames += data.remaining() / (2 * channels)
            limit(frames <= 7200L * rate)
            data.order(ByteOrder.LITTLE_ENDIAN)
            while (data.hasRemaining()) {
                val left = data.short.toInt()
                val mono = if (channels == 2) (left + data.short.toInt()) / 2 else left
                var remaining = MeetingWav.SAMPLE_RATE
                while (remaining > 0) {
                    val share = minOf(rate - weight, remaining)
                    sum += mono.toLong() * share
                    weight += share
                    remaining -= share
                    if (weight == rate) emit()
                }
            }
        }

        private fun emit() {
            val sample = (sum / weight).toInt()
            block[used++] = sample.toByte()
            block[used++] = (sample shr 8).toByte()
            weight = 0
            sum = 0
            if (used == block.size) flush()
        }

        private fun flush() {
            check()
            if (used > 0) append(block, used)
            used = 0
        }

        fun finish() {
            valid(frames > 0)
            if (weight > 0) emit()
            flush()
        }
    }
}
