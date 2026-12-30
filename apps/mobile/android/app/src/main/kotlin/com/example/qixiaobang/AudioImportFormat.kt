package com.example.qixiaobang

import com.example.qixiaobang.AudioImport.fail
import com.example.qixiaobang.AudioImport.limit
import com.example.qixiaobang.AudioImport.valid
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer

/** 系统提取器可能把截断、跳过坏帧也报告成 EOF。送解码器前独立核对容器边界、
 * 帧序列和样本数量，解码后还要核对系统实际读出的包数、音频时长及 EOS。
 */
internal class AudioImportFormat(private val file: File, private val check: () -> Unit) {
    data class Plan(
        val mime: String, val packets: Int, val durationUs: Long = 0,
        val rate: Int = 0, val channels: Int = 0, val offset: Long = 0, val bytes: Long = 0,
    ) {
        /** 系统解码器可能扣除编码延迟和尾部填充。允许有限的首尾差异，不能用
         * 容器时长或单独一个 EOS 代替实际 PCM、输入包和样本表的联合完成检查。 */
        fun verify(inputEnd: Boolean, outputEnd: Boolean, read: Int, encoded: Long,
                   declaredUs: Long, actualUs: Long, outputRate: Int) {
            valid(inputEnd && outputEnd && read > 0 && actualUs > 0 && outputRate in 8000..192000)
            limit(actualUs <= AudioImport.MAX_US)
            valid(read == packets || (mime == "audio/mpeg" && read == packets - 1))
            if (bytes > 0) valid(encoded == bytes)
            val expected = if (durationUs > 0) durationUs else declaredUs
            valid(expected > 0)
            limit(expected <= AudioImport.MAX_US)
            val tolerance = minOf(150_000L, 3456_000_000L / outputRate, expected / 2)
            valid(kotlin.math.abs(expected - actualUs) <= tolerance)
        }
    }

    fun inspect(): Plan = RandomAccessFile(file, "r").use { input ->
        limit(input.length() <= AudioImport.MAX_INPUT)
        valid(input.length() >= 12)
        check()
        val magic = input.readInt()
        val second = input.readInt()
        when {
            magic == 0x52494646 -> wave(input)
            second == 0x66747970 -> mp4(input)
            magic ushr 8 == 0x494433 || magic ushr 21 == 0x7ff -> frames(input)
            else -> fail(AudioImport.UNSUPPORTED)
        }
    }

    private fun RandomAccessFile.le32() = Integer.reverseBytes(readInt()).toLong() and 0xffffffffL
    private fun RandomAccessFile.le16() = java.lang.Short.reverseBytes(readShort()).toInt() and 65535

    /** PCM WAV 本身已经是解码样本，跳过元数据后顺序读取，拒绝重复块、悬空尾部和非整帧。 */
    private fun wave(input: RandomAccessFile): Plan = with(input) {
        seek(4)
        valid(le32() + 8 == length() && readInt() == 0x57415645)
        var rate = 0
        var channels = 0
        var offset = 0L
        var size = 0L
        var chunks = 0
        while (filePointer < length()) {
            check()
            valid(++chunks <= 4096 && length() - filePointer >= 8)
            val tag = readInt()
            val count = le32()
            val end = filePointer + count + count % 2
            valid(end <= length())
            when (tag) {
                0x666d7420 -> { // fmt
                    valid(rate == 0 && count >= 16)
                    if (le16() != 1) fail(AudioImport.UNSUPPORTED)
                    channels = le16()
                    rate = le32().toInt()
                    val perSecond = le32()
                    val align = le16()
                    if (le16() != 16 || channels !in 1..2 || rate !in 8000..192000) fail(AudioImport.UNSUPPORTED)
                    valid(align == channels * 2 && perSecond == rate.toLong() * align)
                }
                0x64617461 -> { // data
                    valid(offset == 0L && rate > 0 && count > 0 && count % (channels * 2) == 0L)
                    offset = filePointer
                    size = count
                }
            }
            seek(end)
        }
        valid(size > 0)
        val duration = size * 1_000_000 / (channels * 2 * rate)
        limit(duration <= AudioImport.MAX_US)
        Plan("audio/raw", 0, duration, rate, channels, offset, size)
    }

    /** 只允许单轨非分片 AAC MP4。按父盒边界遍历，不在音频正文里搜索标签。
     * 单个 mp4a 描述、soun 处理器、完整 stsz 样本表均须存在，显式拒绝加密和视频。
     */
    private fun mp4(input: RandomAccessFile): Plan = with(input) {
        var boxes = 0
        var tracks = 0
        var audio = false
        var aac = false
        var count = 0
        var payload = 0L
        var sampleBytes = 0L
        var timescale = 0L
        var ticks = 0L
        var timedSamples = 0L
        fun walk(end: Long, depth: Int) {
            valid(depth <= 6)
            while (filePointer < end) {
                check()
                val start = filePointer
                valid(++boxes <= 16384 && end - start >= 8)
                var size = readInt().toLong() and 0xffffffffL
                val tag = readInt()
                if (size == 1L) size = readLong()
                if (size == 0L) size = end - start
                valid(size >= filePointer - start && size <= end - start)
                val next = start + size
                when (tag) {
                    0x6d646864 -> { // mdhd：音轨自己的时间基准，不采用 movie duration。
                        valid(timescale == 0L && next - filePointer >= 20)
                        val version = readUnsignedByte()
                        skipBytes(3)
                        valid(version in 0..1)
                        skipBytes(if (version == 0) 8 else 16)
                        valid(next - filePointer >= 4)
                        timescale = readInt().toLong() and 0xffffffffL
                        valid(timescale in 1..1_000_000_000L)
                    }
                    0x73747473 -> { // stts：独立核对样本表覆盖全部包的实际时间。
                        valid(timedSamples == 0L && next - filePointer >= 8)
                        skipBytes(4)
                        val entries = readInt()
                        valid(entries in 1..1_500_000 && next - filePointer == entries * 8L)
                        repeat(entries) {
                            check()
                            val n = readInt().toLong() and 0xffffffffL
                            val delta = readInt().toLong() and 0xffffffffL
                            valid(n in 1..1_500_000 && delta in 1..1_000_000_000)
                            timedSamples += n
                            ticks += n * delta
                            valid(timedSamples <= 1_500_000 && ticks <= 7_200_000_000_000L)
                        }
                    }
                    0x6d6f6f76, 0x6d646961, 0x6d696e66, 0x7374626c -> walk(next, depth + 1) // moov/mdia/minf/stbl
                    0x7472616b -> { valid(++tracks == 1); walk(next, depth + 1) }
                    0x68646c72 -> { // hdlr
                        valid(!audio && next - filePointer >= 12)
                        skipBytes(8)
                        valid(readInt() == 0x736f756e)
                        audio = true
                    }
                    0x73747364 -> { // stsd
                        valid(!aac && next - filePointer >= 16)
                        skipBytes(4)
                        valid(readInt() == 1)
                        val length = readInt()
                        valid(length >= 36 && length.toLong() == next - filePointer + 4)
                        val codec = readInt()
                        valid(codec != 0x656e6361)
                        if (codec != 0x6d703461) fail(AudioImport.UNSUPPORTED)
                        aac = true
                    }
                    0x7374737a -> { // stsz
                        valid(count == 0 && next - filePointer >= 12)
                        skipBytes(4)
                        val fixed = readInt()
                        count = readInt()
                        valid(count in 1..1_500_000 && fixed in 0..1_048_576)
                        valid(next - filePointer == if (fixed == 0) count * 4L else 0L)
                        if (fixed > 0) sampleBytes = fixed.toLong() * count
                        else {
                            val buf = ByteBuffer.allocate(16384)
                            var left = count
                            while (left > 0) {
                                check()
                                val n = minOf(left, buf.capacity() / 4)
                                readFully(buf.array(), 0, n * 4)
                                buf.rewind()
                                repeat(n) {
                                    val bytes = buf.int
                                    valid(bytes in 1..1_048_576)
                                    sampleBytes += bytes
                                }
                                left -= n
                            }
                        }
                    }
                    0x6d646174 -> payload += next - filePointer // mdat
                    0x70737368, 0x73656e63, 0x73696e66, 0x6d6f6f66 -> fail() // pssh/senc/sinf/moof
                }
                seek(next)
            }
        }
        seek(0)
        walk(length(), 0)
        valid(tracks == 1 && audio && aac && count > 0 && sampleBytes in 1..payload)
        valid(timescale > 0 && timedSamples == count.toLong())
        // 除法拆开防溢出，时长由 stts 推导，声明和实际 PCM 仍在解码后复核。
        limit(ticks <= 7200L * timescale)
        val duration = ticks / timescale * 1_000_000L + ticks % timescale * 1_000_000L / timescale
        Plan("audio/mp4a-latm", count, durationUs = duration, bytes = sampleBytes)
    }

    /** ADTS AAC 和 MPEG Layer III 没有可靠的文件总长。逐帧检查同步字、采样率和帧长，
     * 不允许解码器遇到坏帧后跳到下一个同步字。支持开头 ID3v2 与结尾 ID3v1。
     */
    private fun frames(input: RandomAccessFile): Plan = with(input) {
        val rates = intArrayOf(96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)
        val v1 = intArrayOf(0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        val v2 = intArrayOf(0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        val header = ByteArray(10)
        fun byte(i: Int) = header[i].toInt() and 255
        seek(0)
        readFully(header)
        var pos = 0L
        if (byte(0) == 73 && byte(1) == 68 && byte(2) == 51) {
            valid(byte(3) in 2..4)
            for (i in 6..9) {
                valid(byte(i) < 128)
                pos = pos * 128 + byte(i)
            }
            pos += if (byte(3) == 4 && byte(5) and 16 != 0) 20 else 10
        }
        var packets = 0
        var aac = false
        var rate = 0
        var samples = 0L
        var expected = 0
        while (pos < length()) {
            check()
            valid(length() - pos >= 7 && packets < 1_500_000)
            seek(pos)
            readFully(header, 0, 7)
            if (length() - pos == 128L && byte(0) == 84 && byte(1) == 65 && byte(2) == 71) break
            valid(byte(0) == 255 && byte(1) and 224 == 224)
            val adts = byte(1) and 246 == 240
            if (packets == 0) aac = adts else valid(aac == adts)
            val freq: Int
            val size: Int
            if (aac) {
                val index = (byte(2) shr 2) and 15
                valid(index in rates.indices && byte(6) and 3 == 0)
                freq = rates[index]
                size = ((byte(3) and 3) shl 11) + (byte(4) shl 3) + (byte(5) shr 5)
                valid(size > if (byte(1) and 1 == 1) 7 else 9)
                samples += 1024
            } else {
                val version = (byte(1) shr 3) and 3
                val index = (byte(2) shr 2) and 3
                val bitrate = byte(2) shr 4
                valid(version != 1 && byte(1) and 6 == 2 && index < 3 && bitrate in 1..14)
                freq = rates[when (index) { 0 -> 4; 1 -> 3; else -> 5 }] /
                    when (version) { 3 -> 1; 2 -> 2; else -> 4 }
                size = (if (version == 3) 144000 * v1[bitrate] else 72000 * v2[bitrate]) / freq +
                    ((byte(2) shr 1) and 1)
                samples += if (version == 3) 1152 else 576
                if (packets == 0) {
                    val mono = byte(3) shr 6 == 3
                    val side = if (version == 3) { if (mono) 17 else 32 } else { if (mono) 9 else 17 }
                    val xing = pos + 4 + side + if (byte(1) and 1 == 0) 2 else 0
                    if (xing + 12 <= pos + size) {
                        seek(xing)
                        val tag = readInt()
                        if ((tag == 0x58696e67 || tag == 0x496e666f) && readInt() and 1 != 0) {
                            expected = readInt()
                            valid(expected > 0)
                        }
                    }
                }
            }
            if (rate == 0) rate = freq else valid(rate == freq)
            valid(size.toLong() <= length() - pos)
            pos += size
            packets++
        }
        valid(packets > 0 && (expected == 0 || expected == packets - 1))
        val duration = samples * 1_000_000L / rate
        limit(duration <= AudioImport.MAX_US)
        Plan(if (aac) "audio/mp4a-latm" else "audio/mpeg", packets, duration, rate)
    }
}
