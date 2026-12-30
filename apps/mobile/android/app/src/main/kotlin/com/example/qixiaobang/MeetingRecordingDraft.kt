package com.example.qixiaobang

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.security.MessageDigest

/** App-private, non-backed-up PCM journal. Identity context is hashed before any disk IO.
 * Each bounded record has a digest and a commit marker; fsync completes before append returns.
 * A killed process can lose the in-flight record, never promote its partial bytes to audio.
 * Readers validate all committed records and ignore only an incomplete final record. They do
 * not repair/overwrite a damaged draft: explicit deletion is the sole destructive operation.
 * The bridge owns the only writer; all control operations are serialized on its main thread.
 */
internal class MeetingRecordingDraft(
    private val privateRoot: File,
    scope: String,
    purpose: String,
    val limitMs: Long,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    companion object {
        private const val MAGIC = 0x51584431
        private const val COMMIT = 0x434d5431
        private const val HEADER_SIZE = 44L // magic, duration limit, hashed context
        private const val RECORD_OVERHEAD = 48L // length, timestamp, SHA-256, commit
        private const val MAX_RECORD_BYTES = 3200
        private const val MAX_JOURNAL_BYTES = 12L * 1024 * 1024
        private const val MAX_DRAFTS = 4
        private const val MAX_TOTAL_BYTES = MAX_DRAFTS * MAX_JOURNAL_BYTES
        private val ownedName = Regex("[a-f0-9]{64}\\.pcmjournal")
        private val gate = Any()
        // Prevent a second bridge in the same process from deleting/rebinding a live writer.
        private val writers = mutableSetOf<String>()
        private fun unavailable(): Nothing = throw MeetingWav.Failure("draft_unavailable")
        private fun corrupt(): Nothing = throw MeetingWav.Failure("draft_corrupt")
        private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)
    }

    private val key: ByteArray
    private val filename: String
    private val maxPcmBytes = limitMs * 32L

    init {
        val scopeBytes = scope.toByteArray(Charsets.UTF_8)
        if (scopeBytes.isEmpty() || scopeBytes.size > 2048 ||
            (purpose != "meeting" && purpose != "short_voice") ||
            limitMs != if (purpose == "meeting") 300000L else 60000L) {
            throw MeetingWav.Failure("invalid_audio")
        }
        key = sha(purpose.toByteArray(Charsets.US_ASCII) + byteArrayOf(0) + scopeBytes)
        filename = key.joinToString("") { "%02x".format(it.toInt() and 255) } + ".pcmjournal"
    }

    data class Snapshot(val bytes: ByteArray, val durationMs: Long, val updatedAtMs: Long)

    private fun root(): File {
        // Reject links at the private parent, journal root and individual file boundaries.
        // No caller-supplied path component is ever used; this is not shared/external storage.
        if (privateRoot.canonicalFile != privateRoot.absoluteFile || !privateRoot.isDirectory) unavailable()
        val directory = File(privateRoot, "qxb_recording_drafts")
        if (directory.canonicalFile != directory.absoluteFile) unavailable()
        if ((!directory.exists() && !directory.mkdir()) || !directory.isDirectory) unavailable()
        return directory
    }

    private fun checkedFile(directory: File, name: String): File {
        if (!ownedName.matches(name)) unavailable()
        val file = File(directory, name)
        if (file.canonicalFile != file.absoluteFile || (file.exists() && !file.isFile)) unavailable()
        return file
    }

    private fun file(): File = checkedFile(root(), filename)
    /** Check the bounded namespace without deleting another account's recording. Age and
     * quota never silently expire audio; explicit owner deletion/upload acknowledgement is
     * required. Unknown files or links close writes rather than trigger recursive cleanup.
     */
    private fun checkEntries(directory: File) {
        val entries = directory.listFiles() ?: unavailable()
        if (entries.size > MAX_DRAFTS + 1) unavailable()
        for (entry in entries) {
            checkedFile(directory, entry.name)
        }
    }

    /** Returns a sealed canonical WAV from committed PCM only. Never opens the microphone. */
    fun read(): Snapshot? = synchronized(gate) {
        try {
            val target = file()
            if (!target.exists()) return@synchronized null
            if (target.absolutePath in writers) throw MeetingWav.Failure("busy")
            if (target.length() !in HEADER_SIZE..MAX_JOURNAL_BYTES) corrupt()
            RandomAccessFile(target, "r").use { stream ->
                if (stream.readInt() != MAGIC || stream.readLong() != limitMs) corrupt()
                val storedKey = ByteArray(32).also { stream.readFully(it) }
                if (!MessageDigest.isEqual(storedKey, key)) corrupt()
                val pcm = ByteArrayOutputStream()
                var updated = 0L
                while (stream.filePointer < stream.length()) {
                    // A process may die during any field of the next record. No commit marker
                    // means no new audio is admitted; prior checked records remain recoverable.
                    if (stream.length() - stream.filePointer < RECORD_OVERHEAD) break
                    val count = stream.readInt()
                    val timestamp = stream.readLong()
                    if (count !in 2..MAX_RECORD_BYTES || count % 2 != 0 || timestamp <= 0) corrupt()
                    if (stream.length() - stream.filePointer < 32L + count + 4L) break
                    val digest = ByteArray(32).also { stream.readFully(it) }
                    val bytes = ByteArray(count).also { stream.readFully(it) }
                    if (stream.readInt() != COMMIT) corrupt()
                    val metadata = ByteBuffer.allocate(12).putInt(count).putLong(timestamp).array()
                    if (!MessageDigest.isEqual(digest, sha(metadata + bytes))) corrupt()
                    if (pcm.size().toLong() + count > maxPcmBytes || timestamp < updated) corrupt()
                    pcm.write(bytes)
                    updated = timestamp
                }
                // A header-only crash remnant is unresolved, not an absent draft. Offer
                // explicit deletion rather than let a new start collide indefinitely.
                if (pcm.size() == 0) corrupt()
                val data = pcm.toByteArray()
                Snapshot(MeetingWav.header(data.size) + data, (data.size + 31L) / 32L, updated)
            }
        } catch (failure: MeetingWav.Failure) { throw failure }
        catch (_: Exception) { unavailable() }
    }

    fun exists(): Boolean = synchronized(gate) {
        try { file().exists() } catch (_: Exception) { unavailable() }
    }

    /** Exclusive creation is checked before hardware starts. Empty crash remnants can be
     * explicitly deleted, but start never overwrites even a damaged or partial old journal.
     */
    fun begin(): Writer = synchronized(gate) {
        try {
            val directory = root()
            checkEntries(directory)
            val target = checkedFile(directory, filename)
            if (target.exists() || target.absolutePath in writers) throw MeetingWav.Failure("draft_exists")
            val entries = directory.listFiles() ?: unavailable()
            if (entries.size >= MAX_DRAFTS || entries.sumOf { checkedFile(directory, it.name).length() } +
                MAX_JOURNAL_BYTES > MAX_TOTAL_BYTES) throw MeetingWav.Failure("draft_quota")
            if (!target.createNewFile()) throw MeetingWav.Failure("draft_exists")
            var stream: RandomAccessFile? = null
            try {
                stream = RandomAccessFile(target, "rw")
                stream.writeInt(MAGIC)
                stream.writeLong(limitMs)
                stream.write(key)
                stream.fd.sync()
                writers.add(target.absolutePath)
                Writer(target, stream)
            } catch (_: Exception) {
                try { stream?.close() } catch (_: Exception) { }
                target.delete() // No writer was published and no PCM has been committed.
                unavailable()
            }
        } catch (failure: MeetingWav.Failure) { throw failure }
        catch (_: Exception) { unavailable() }
    }

    fun delete() = synchronized(gate) {
        try {
            val target = file()
            if (target.absolutePath in writers) throw MeetingWav.Failure("busy")
            if (target.exists() && !target.delete()) unavailable()
        } catch (failure: MeetingWav.Failure) { throw failure }
        catch (_: Exception) { unavailable() }
    }

    inner class Writer internal constructor(private val target: File, private val stream: RandomAccessFile) {
        private var closed = false
        private var broken = false
        private var pcmBytes = 0L
        private var updated = 0L
        private var committedLength = HEADER_SIZE

        /** A failed append is terminal. Roll back to the previous committed boundary when
         * possible; an unrolled partial tail is ignored by recovery. Never report success or
         * retry against a missing/replaced path after storage becomes unavailable.
         */
        fun append(bytes: ByteArray, count: Int) = synchronized(gate) {
            if (closed || broken) unavailable()
            val boundary = committedLength
            try {
                if (file() != target || !target.exists() || target.length() != boundary ||
                    count !in 2..minOf(bytes.size, MAX_RECORD_BYTES) || count % 2 != 0 ||
                    pcmBytes + count > maxPcmBytes || boundary + RECORD_OVERHEAD + count > MAX_JOURNAL_BYTES) unavailable()
                val timestamp = maxOf(clock(), updated, 1L)
                val metadata = ByteBuffer.allocate(12).putInt(count).putLong(timestamp).array()
                stream.seek(boundary)
                stream.write(metadata)
                stream.write(sha(metadata + bytes.copyOf(count)))
                stream.write(bytes, 0, count)
                stream.writeInt(COMMIT)
                stream.fd.sync()
                pcmBytes += count
                updated = timestamp
                committedLength = boundary + RECORD_OVERHEAD + count
            } catch (_: Exception) {
                broken = true
                try { stream.setLength(boundary); stream.fd.sync() } catch (_: Exception) { }
                unavailable()
            }
        }

        fun close() = synchronized(gate) {
            if (!closed) {
                closed = true
                try { stream.close() } finally { writers.remove(target.absolutePath) }
            }
        }
    }
}
