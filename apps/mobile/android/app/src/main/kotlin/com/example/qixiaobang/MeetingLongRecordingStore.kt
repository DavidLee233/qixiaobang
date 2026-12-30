package com.example.qixiaobang

import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.util.UUID

/** Long meetings have a separate private namespace; the existing short draft format is untouched.
 * A manifest owns a stable UUID and a hash of the caller's frozen scope. PCM is append-only,
 * with at most 100 ms per checksummed commit. Segment boundaries are exact PCM byte offsets,
 * never recorder restarts. Recovery validates records with bounded memory, ignores only an
 * incomplete final record, and never opens a device. Only an explicit delete removes audio.
 * The monitor protects metadata and the sole hardware appender, never WAV decoding. A failed append
 * is terminal and progress is published only after fsync. No path/scope escapes through replies.
 */
internal class MeetingLongRecordingStore private constructor(
    private val base: File, private val key: ByteArray,
    private val checkpointSync: ((java.io.FileDescriptor) -> Unit)?,
) {
    constructor(base: File, scope: String, checkpointSync: (java.io.FileDescriptor) -> Unit = { it.sync() }) :
        this(base, scopeKey(scope), checkpointSync)

    companion object {
        const val SEGMENT_BYTES = 9_600_000
        const val MAX_BYTES = SEGMENT_BYTES * 24
        const val MAX_JOURNAL_BYTES = SEGMENT_BYTES + 4_000_000
        const val STORAGE_RESERVE_BYTES = MAX_JOURNAL_BYTES * 24L + 8_000_000L
        private const val COMMIT = 0x514c4331
        private val leases = mutableSetOf<String>()
        private var importing: File? = null
        private val stagingName = Regex("qxb_audio_import_[0-9a-f-]{36}")
        private val names = Regex("(?:manifest|[0-9]{2}\\.pcm)")
        private fun fail(code: String = "draft_corrupt"): Nothing = throw MeetingWav.Failure(code)
        private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)
        private fun scopeKey(scope: String): ByteArray {
            if (scope.isEmpty() || scope.toByteArray(Charsets.UTF_8).size > 2048) fail("invalid_audio")
            return sha(("qxb-long-v1:" + scope).toByteArray(Charsets.UTF_8))
        }

        // 仅回收私有暂存树，不追随符号链接，不扫描或删除正式草稿。进程被杀时下次绑定重试。
        private fun removeStage(dir: File, depth: Int = 0) {
            if (depth > 3 || dir.canonicalFile != dir.absoluteFile) return
            if (dir.isDirectory) dir.listFiles()?.forEach { removeStage(it, depth + 1) }
            dir.delete()
        }
    }
    private val root: File
    private val sizes = mutableListOf<Int>()
    private var stream: RandomAccessFile? = null
    private var broken = false
    var sessionId = ""; private set
    var interrupted = false; private set
    var sealed = true; private set

    init {
        if (base.canonicalFile != base.absoluteFile || !base.isDirectory) fail("draft_unavailable")
        if (checkpointSync != null) synchronized(leases) {
            base.listFiles()?.filter { stagingName.matches(it.name) && it != importing }
                ?.forEach { removeStage(it) }
        }
        val namespace = File(base, "qxb_long_meetings")
        if (namespace.canonicalFile != namespace.absoluteFile ||
            (!namespace.exists() && !namespace.mkdir()) || !namespace.isDirectory) fail("draft_unavailable")
        root = File(namespace, key.joinToString("") { "%02x".format(it.toInt() and 255) })
        if (root.canonicalFile != root.absoluteFile) fail("draft_unavailable")

    }
    private fun file(name: String): File {
        if (!names.matches(name) || root.canonicalFile != root.absoluteFile) fail("draft_unavailable")
        val target = File(root, name)
        if (target.canonicalFile != target.absoluteFile || (target.exists() && !target.isFile)) fail("draft_unavailable")
        return target
    }
    private fun segment(index: Int) = file("%02d.pcm".format(index))
    private fun manifest() {
        // Fixed-size manifest is updated in place only for terminal flags. UUID is immutable.
        RandomAccessFile(file("manifest"), "rw").use {
            it.writeInt(0x514c4d31); it.write(key)
            val id = UUID.fromString(sessionId)
            it.writeLong(id.mostSignificantBits); it.writeLong(id.leastSignificantBits)
            it.writeBoolean(sealed); it.writeBoolean(interrupted); it.setLength(54); it.fd.sync()
        }
    }
    @Synchronized fun recover() {
        if (!root.exists()) return
        synchronized(leases) { if (root.absolutePath in leases) fail("busy") }
        if (!root.isDirectory) fail()
        val entries = root.listFiles() ?: fail("draft_unavailable")
        if (entries.size > 25) fail()
        entries.forEach { file(it.name) }
        RandomAccessFile(file("manifest"), "r").use {
            if (it.length() != 54L || it.readInt() != 0x514c4d31) fail()
            if (!MessageDigest.isEqual(ByteArray(32).also(it::readFully), key)) fail()
            sessionId = UUID(it.readLong(), it.readLong()).toString()
            sealed = it.readBoolean(); interrupted = it.readBoolean() || !sealed
        }
        for (index in 0 until 24) {
            if (!segment(index).exists()) break
            if (sizes.isNotEmpty() && sizes.last() != SEGMENT_BYTES) fail()
            sizes.add(scan(index, null))
        }
        if (entries.size != sizes.size + 1) fail()
        // Recovery is terminal even when the last process died while recording/paused.
        sealed = true
    }
    /** Scan at most one bounded record at a time. No two-hour WAV or PCM is materialized. */
    private fun scan(index: Int, output: RandomAccessFile?): Int {
        var total = 0
        RandomAccessFile(segment(index), "r").use { input ->
            if (input.length() > MAX_JOURNAL_BYTES.toLong()) fail()
            while (input.filePointer < input.length()) {
                if (input.length() - input.filePointer < 40) break
                val count = input.readInt()
                if (count !in 2..3200 || count % 2 != 0) fail()
                if (input.length() - input.filePointer < count + 36L) break
                val digest = ByteArray(32).also(input::readFully)
                val pcm = ByteArray(count).also(input::readFully)
                if (input.readInt() != COMMIT || !MessageDigest.isEqual(sha(pcm), digest)) fail()
                total += count
                if (total > SEGMENT_BYTES) fail()
                output?.write(pcm)
            }
        }
        return total
    }
    fun exists(): Boolean = root.exists()
    @Synchronized fun begin() {
        if (root.exists()) fail("draft_exists")
        synchronized(leases) {
            if (root.absolutePath in leases) fail("busy")
            checkQuota()
            if (!root.mkdir()) fail("draft_unavailable")
            leases.add(root.absolutePath)
        }
        sessionId = UUID.randomUUID().toString(); sealed = false; interrupted = false
        try { manifest() } catch (error: Exception) {
            synchronized(leases) { leases.remove(root.absolutePath) }; throw error
        }
    }
    @Synchronized fun append(bytes: ByteArray, count: Int) {
        if (broken || sealed || sessionId.isEmpty() || count <= 0 || count > bytes.size || count % 2 != 0) fail("draft_unavailable")
        var offset = 0
        try {
            while (offset < count && totalBytes() < MAX_BYTES) {
                if (sizes.isEmpty() || sizes.last() == SEGMENT_BYTES) {
                    closeSegment()
                    val target = segment(sizes.size)
                    if (!target.createNewFile()) fail("draft_exists")
                    sizes.add(0); stream = RandomAccessFile(target, "rw")
                }
                val index = sizes.lastIndex
                val accepted = minOf(count - offset, 3200, SEGMENT_BYTES - sizes[index])
                val pcm = bytes.copyOfRange(offset, offset + accepted)
                val target = stream ?: fail("draft_unavailable")
                val boundary = target.filePointer
                try {
                    // Hardware may return short reads. Bound metadata as well as PCM so
                    // a valid small-block journal is recoverable and never grows unchecked.
                    if (boundary + accepted + 40 > MAX_JOURNAL_BYTES) fail("draft_quota")
                    target.writeInt(accepted); target.write(sha(pcm)); target.write(pcm); target.writeInt(COMMIT)
                    checkpointSync?.invoke(target.fd)
                } catch (error: Exception) {
                    try { target.setLength(boundary); target.fd.sync() } catch (_: Exception) { }
                    throw error
                }
                sizes[index] += accepted; offset += accepted
            }
        } catch (_: Exception) { broken = true; interrupted = true; fail("draft_unavailable") }
    }
    private fun closeSegment() {
        val closing = stream ?: return
        stream = null
        // 录音仍按每次提交同步。未发布的导入无需逐帧恢复，在每段关闭前同步一次即可。
        closing.use { if (checkpointSync == null) it.fd.sync() }
    }
    @Synchronized fun finish(wasInterrupted: Boolean) {
        closeSegment()
        if (sessionId.isEmpty()) return
        interrupted = interrupted || wasInterrupted || broken; sealed = true
        try { manifest() } finally { synchronized(leases) { leases.remove(root.absolutePath) } }
    }
    @Synchronized fun totalBytes(): Int = sizes.sum()

    private fun checkQuota() {
        val siblings = root.parentFile?.listFiles() ?: fail("draft_unavailable")
        if (siblings.size >= 4 || base.usableSpace < STORAGE_RESERVE_BYTES) fail("draft_quota")
    }

    /** 只保留绑定后的摘要。独占正式目标但不创建它，暂存树不在草稿发现目录内。
     * 另一个 Activity 即使赶在选择器返回时开始录音，也只能有一方取得同一目标。
     */
    fun beginImport(): Import = synchronized(leases) {
        if (root.exists() || sessionId.isNotEmpty()) fail("draft_exists")
        if (importing != null || root.absolutePath in leases) fail("busy")
        checkQuota()
        val dir = File(base, "qxb_audio_import_" + UUID.randomUUID())
        if (!dir.mkdir()) fail("draft_unavailable")
        val transaction = Import(dir)
        importing = dir
        leases.add(root.absolutePath)
        transaction
    }

    inner class Import internal constructor(private val dir: File) : java.io.Closeable {
        val source = File(dir, "source")
        private var staged: MeetingLongRecordingStore? = null
        private var ready = false

        /** 工作线程写入；与录音达到上限自动结束不同，导入超出一帧也须整体拒绝。 */
        fun decode(block: ((ByteArray, Int) -> Unit) -> Unit) {
            check(staged == null)
            val output = MeetingLongRecordingStore(dir, key, null)
            staged = output
            output.begin()
            block { bytes, count ->
                if (count > MAX_BYTES - output.totalBytes()) fail("audio_import_limit")
                output.append(bytes, count)
            }
            if (output.totalBytes() == 0 || output.broken) fail("audio_import_invalid")
            output.finish(false)
            if (source.exists() && !source.delete()) fail("draft_unavailable")
            ready = true
        }

        /** 主线程再次确认页面代次后才进入此处。同一私有文件系统内一次改名发布，
         * 不复制音频，不覆盖已经存在的会话。直接接管已验证的分段长度，不在主线程重扫。
         */
        fun publish() = synchronized(leases) {
            val output = staged ?: fail("draft_unavailable")
            if (!ready || importing != dir || root.canonicalFile != root.absoluteFile) fail("draft_unavailable")
            if (root.exists() || sessionId.isNotEmpty()) fail("draft_exists")
            if ((root.parentFile?.listFiles()?.size ?: 4) >= 4) fail("draft_quota")
            if (!output.root.renameTo(root)) fail("draft_unavailable")
            sessionId = output.sessionId
            sizes.addAll(output.sizes)
            sealed = true
            interrupted = false
            ready = false
        }

        override fun close() = synchronized(leases) {
            if (importing != dir) return@synchronized
            try {
                staged?.let {
                    try { it.stream?.close() } catch (_: Exception) { }
                    leases.remove(it.root.absolutePath)
                }
                removeStage(dir)
            } finally {
                leases.remove(root.absolutePath)
                importing = null
            }
        }
    }
    @Synchronized fun status(recording: Boolean, paused: Boolean, activeBackground: Boolean): Map<String, Any> {
        val segments = sizes.mapIndexedNotNull { index, size ->
            if (size == 0 || (recording && !paused && size < SEGMENT_BYTES)) null
            else mapOf("index" to index, "durationMs" to (size + 31L) / 32L)
        }
        return mapOf("sessionId" to sessionId, "available" to (sizes.any { it > 0 }),
            "segments" to segments, "recording" to (recording && !paused), "paused" to paused,
            "interrupted" to interrupted, "durationMs" to (totalBytes() + 31L) / 32L,
            "activeBackground" to activeBackground)
    }
    /** 在提交锁内固定可读前缀并打开独立只读句柄。满段不会再追加，暂停后恢复也只会
     * 追加到已提交前缀之后。先打开再交给读线程，避免删除重建后按同名路径读到新会话。
     * 调用者负责关闭句柄；文件校验、分配 WAV 和拷贝均不占用下一帧的写锁。
     */
    @Synchronized fun openSegment(index: Int, allowPartial: Boolean = false): SegmentReader {
        if (index !in sizes.indices || sizes[index] <= 0 || (!sealed && !allowPartial && sizes[index] < SEGMENT_BYTES)) fail("not_recording")
        return SegmentReader(RandomAccessFile(segment(index), "r"), sizes[index], interrupted, sessionId)
    }
    fun read(index: Int, allowPartial: Boolean = false): Map<String, Any> =
        openSegment(index, allowPartial).use { it.wav() }

    class SegmentReader(
        private val input: RandomAccessFile,
        val size: Int,
        private val interrupted: Boolean,
        val sessionId: String,
    ) : java.io.Closeable {
        override fun close() = input.close()

        fun wav(): Map<String, Any> {
            if (input.length() > MAX_JOURNAL_BYTES.toLong()) fail()
            val bytes = ByteArray(44 + size)
            MeetingWav.header(size).copyInto(bytes)
            val verifier = MessageDigest.getInstance("SHA-256")
            val digest = ByteArray(32)
            var cursor = 44
            while (cursor < bytes.size) {
                val count = input.readInt()
                if (count !in 2..3200 || count % 2 != 0 || cursor + count > bytes.size) fail()
                input.readFully(digest)
                input.readFully(bytes, cursor, count)
                verifier.update(bytes, cursor, count)
                if (input.readInt() != COMMIT || !MessageDigest.isEqual(digest, verifier.digest())) fail()
                cursor += count
            }
            return mapOf("bytes" to bytes, "durationMs" to (size + 31L) / 32L, "interrupted" to interrupted)
        }
    }
    @Synchronized fun delete() {
        synchronized(leases) { if (root.absolutePath in leases) fail("busy") }
        if (stream != null || !sealed) fail("busy")
        if (root.exists()) {
            val entries = root.listFiles() ?: fail("draft_unavailable")
            entries.forEach { file(it.name) }
            entries.forEach { if (!it.delete()) fail("draft_unavailable") }
            if (!root.delete()) fail("draft_unavailable")
        }
        sessionId = ""; sizes.clear(); interrupted = false; broken = false
    }
}
