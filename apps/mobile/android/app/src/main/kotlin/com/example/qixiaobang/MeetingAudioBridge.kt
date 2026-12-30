package com.example.qixiaobang

import android.Manifest
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioRecordingConfiguration
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.io.RandomAccessFile
import java.util.concurrent.atomic.AtomicInteger

/** Activity 所有的本地音频能力：不接受 URL、路径或凭据，不请求外部服务。
 * 草稿绑定只接收不透明身份上下文，在持久层哈希；不把原上下文写入磁盘或日志。
 * 控制状态和 Flutter reply 只在主线程修改；AudioRecord 读帧/写文件使用专用线程。
 * 停止先关闭采集，再由线程补 WAV 头并发布一次终态；重复 stop 返回同一份封口结果。
 * clear/discard/销毁撤销代次，迟到的系统权限或录音完成事件不能重新启动或恢复旧音频。
 */
internal class MeetingAudioBridge(
    private val activity: Activity,
    messenger: BinaryMessenger,
    private val importer: Importer? = null,
) : MethodChannel.MethodCallHandler {
    companion object { const val PERMISSION_REQUEST = 7302 }

    /** 选择器和系统解码由 Activity 注入。只有桥持有绑定状态并决定最终是否发布。 */
    interface Importer {
        fun pick(store: MeetingLongRecordingStore, done: (MeetingLongRecordingStore.Import?, String?) -> Unit)
        fun cancel()
    }

    /** 每次回复只能消费一次，覆盖权限、销毁和异步封口交错到达的情况。 */
    private class Reply(private var result: MethodChannel.Result?) {
        fun success(value: Any?) { val target = result; result = null; target?.success(value) }
        fun error(code: String) { val target = result; result = null; target?.error(code, code, null) }
    }
    private class Capture(val recorder: AudioRecord, val file: File, val epoch: Long,
                          val draft: MeetingRecordingDraft?, val writer: MeetingRecordingDraft.Writer?,
                          val limitMs: Long, val longStore: MeetingLongRecordingStore? = null) {
        @Volatile var stopping = false
        @Volatile var interrupted = false
        @Volatile var discard = false
        @Volatile var deleteDraft = false
        @Volatile var paused = false
        val gate = Object() // 只在暂停时等待；主线程绝不等待读帧线程。
        val pauseReplies = mutableListOf<Reply>()
        var remainingNanos = limitMs * 1_000_000L
        var activeSince = System.nanoTime()
        val pcmBytes = AtomicInteger(0)
        val replies = mutableListOf<Reply>() // 主线程专用，读帧线程不触碰 reply。
        val cleanupReplies = mutableListOf<Reply>()
        var callback: AudioManager.AudioRecordingCallback? = null
    }
    private data class Recorded(val bytes: ByteArray, val durationMs: Long, val interrupted: Boolean)
    private val main = Handler(Looper.getMainLooper())
    private val channel = MethodChannel(messenger, "qxb/meeting_audio")
    private val audioManager = activity.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private var directory: File? = null
    private var destroyed = false
    private var resumed = false
    private var background = false
    private var epoch = 0L
    private var permissionReply: Reply? = null
    private var permissionEpoch = -1L
    private var permissionInFlight = false
    private var permissionGranted = false
    private var capture: Capture? = null
    private var recorded: Recorded? = null
    private var recordingError: String? = null
    private var boundDraft: MeetingRecordingDraft? = null
    private var boundLong: MeetingLongRecordingStore? = null
    private var segmentReply: Reply? = null
    private var importReply: Reply? = null
    private var longBackground = false
    private var longFailure: String? = null
    private var startingLong = false
    private var foregroundPending = false
    private var foregroundReady = false
    private var player: MediaPlayer? = null
    private var playbackFile: File? = null
    private var playbackDuration = 0L
    private var playbackCompleted = false
    private var focusRequest: AudioFocusRequest? = null
    private var receiverRegistered = false

    private val focusListener = AudioManager.OnAudioFocusChangeListener { change ->
        if (change != AudioManager.AUDIOFOCUS_GAIN) main.post { interrupt(cancelPending = true) }
    }
    private val noisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) interrupt(true)
        }
    }
    private val limitRecording = Runnable { stopCapture(interrupted = false) }

    init {
        try {
            // 只清理本桥命名空间内的普通临时 WAV，不递归，不碰其他缓存或用户文件。
            val root = File(activity.cacheDir, "qxb_meeting_audio")
            if ((!root.exists() && !root.mkdir()) || !root.isDirectory) throw IllegalStateException()
            directory = root.canonicalFile
            directory?.listFiles()?.filter {
                it.isFile && it.canonicalFile.parentFile == directory && ownedName(it.name)
            }?.forEach { it.delete() }
            if (Build.VERSION.SDK_INT >= 33) {
                activity.registerReceiver(noisyReceiver, IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY),
                    Context.RECEIVER_NOT_EXPORTED)
            } else {
                @Suppress("DEPRECATION")
                activity.registerReceiver(noisyReceiver, IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY))
            }
            receiverRegistered = true
        } catch (_: Exception) { directory = null }
        channel.setMethodCallHandler(this)
    }

    private fun ownedName(name: String) = (name.startsWith("record-") || name.startsWith("play-")) && name.endsWith(".wav")
    private fun privateFile(prefix: String): File = File.createTempFile(prefix, ".wav", directory ?: throw IllegalStateException())
    private fun isRecordingBusy() = capture != null || permissionReply != null || permissionInFlight

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        val reply = Reply(result)
        if (destroyed || directory == null) { reply.error("unavailable"); return }
        try {
            if (importReply != null && call.method != "clear" && call.method != "longMeetingStatus") {
                throw MeetingWav.Failure("busy")
            }
            when (call.method) {
                "importLongMeeting" -> {
                    requireNoArgs(call)
                    importMeeting(reply)
                }
                "bindLongMeeting" -> {
                    if (isRecordingBusy() || player != null) throw MeetingWav.Failure("busy")
                    boundLong = null
                    longFailure = null
                    val args = call.arguments as? Map<*, *>
                    val scope = args?.get("scope") as? String
                    val background = args?.get("background") as? Boolean
                    if (args?.keys != setOf("scope", "background") || scope == null || background == null)
                        throw MeetingWav.Failure("invalid_audio")
                    longBackground = background
                    // Install before validation so a damaged bound scope can be explicitly deleted.
                    boundLong = MeetingLongRecordingStore(activity.noBackupFilesDir, scope)
                    try { boundLong?.recover() }
                    catch (failure: Exception) { longFailure = (failure as? MeetingWav.Failure)?.code ?: "draft_unavailable"; throw failure }
                    reply.success(longStatus())
                }
                "startLongMeeting" -> {
                    requireNoArgs(call)
                    if (boundLong == null) throw MeetingWav.Failure("draft_unavailable")
                    startRecording(reply, longMode = true)
                }
                "pauseLongMeeting", "resumeLongMeeting", "stopLongMeeting" -> {
                    requireNoArgs(call)
                    if (call.method == "stopLongMeeting") {
                        if (permissionReply != null) cancelPermission()
                        val current = capture
                        if (current?.longStore != null) { current.cleanupReplies.add(reply); stopCapture(false) }
                        else if (current != null) throw MeetingWav.Failure("busy")
                        else if (longFailure != null) reply.error(longFailure!!)
                        else reply.success(null)
                    } else {
                        if (capture?.longStore == null) throw MeetingWav.Failure("not_recording")
                        if (call.method == "pauseLongMeeting") pauseRecording(reply) else resumeRecording(reply)
                    }
                }
                "longMeetingStatus" -> { requireNoArgs(call); reply.success(longStatus()) }
                "readLongMeetingSegment" -> {
                    val args = call.arguments as? Map<*, *>
                    val number = args?.get("index")
                    val index = when (number) { is Int -> number; is Long -> if (number in 0L..23L) number.toInt() else -1; else -> -1 }
                    if (args?.keys != setOf("index") || index !in 0..23) throw MeetingWav.Failure("invalid_audio")
                    readSegment(index, reply)
                }
                "deleteLongMeeting" -> {
                    requireNoArgs(call)
                    if (isRecordingBusy()) throw MeetingWav.Failure("busy")
                    (boundLong ?: throw MeetingWav.Failure("draft_unavailable")).delete(); longFailure = null; reply.success(null)
                }
                "bindRecordingDraft" -> bindRecordingDraft(call, reply)
                "restoreRecordingDraft" -> {
                    if (call.arguments != null) reply.error("invalid_audio")
                    else if (isRecordingBusy() || player != null) reply.error("busy")
                    else {
                        val draft = boundDraft ?: throw MeetingWav.Failure("draft_unavailable")
                        val saved = draft.read() ?: throw MeetingWav.Failure("draft_not_found")
                        recorded = Recorded(saved.bytes, saved.durationMs, true)
                        recordingError = null
                        sendRecorded(reply)
                    }
                }
                "deleteRecordingDraft" -> {
                    if (call.arguments != null) reply.error("invalid_audio")
                    else if (isRecordingBusy()) reply.error("busy")
                    else {
                        (boundDraft ?: throw MeetingWav.Failure("draft_unavailable")).delete()
                        reply.success(null)
                    }
                }
                "startRecording" -> startRecording(reply)
                "pauseRecording" -> pauseRecording(reply)
                "resumeRecording" -> resumeRecording(reply)
                "stopRecording" -> {
                    if (permissionReply != null) cancelPermission()
                    val current = capture
                    if (current != null) {
                        current.replies.add(reply)
                        stopCapture(false)
                    } else sendRecorded(reply)
                }
                "recordingStatus" -> if (recordingError?.startsWith("draft_") == true) reply.error(recordingError!!)
                    else reply.success(recordingStatus())
                "discardRecording" -> discardRecording(reply)
                "loadPlayback" -> loadPlayback(call, reply)
                "play" -> {
                    if (isRecordingBusy()) reply.error("busy")
                    else if (player == null) reply.error("not_loaded")
                    else if (!resumed || background || !acquireFocus()) reply.error("audio_interrupted")
                    else {
                        if (playbackCompleted) player?.seekTo(0)
                        playbackCompleted = false
                        player?.start()
                        reply.success(null)
                    }
                }
                "pause" -> {
                    if (player == null) reply.error("not_loaded")
                    else { pausePlayback(); reply.success(null) }
                }
                "seek" -> {
                    val args = call.arguments as? Map<*, *>
                    val value = args?.get("positionMs")
                    val position = when (value) { is Int -> value.toLong(); is Long -> value; else -> -1L }
                    if (player == null) reply.error("not_loaded")
                    else if (args?.keys != setOf("positionMs") || position !in 0L..playbackDuration) reply.error("invalid_audio")
                    else {
                        if (Build.VERSION.SDK_INT >= 26) player?.seekTo(position, MediaPlayer.SEEK_CLOSEST)
                        else { @Suppress("DEPRECATION") player?.seekTo(position.toInt()) }
                        playbackCompleted = position == playbackDuration
                        if (playbackCompleted) pausePlayback()
                        reply.success(null)
                    }
                }
                "playbackStatus" -> reply.success(mapOf(
                    "positionMs" to if (playbackCompleted) playbackDuration else (player?.currentPosition?.toLong() ?: 0L).coerceIn(0L, playbackDuration),
                    "durationMs" to playbackDuration,
                    "playing" to (player?.isPlaying ?: false), "completed" to playbackCompleted))
                "clear" -> clear(reply)
                else -> result.notImplemented()
            }
        } catch (failure: MeetingWav.Failure) { reply.error(failure.code) }
        catch (_: SecurityException) { reply.error("permission_denied") }
        catch (_: Exception) { reply.error("unavailable") }
    }

    /** 系统选择器会触发 onPause/onStop，不能用失焦判定身份失效。
     * clear/销毁同步撤销回执，工作线程完成后只在原绑定、原请求上提交一次。
     */
    private fun importMeeting(reply: Reply) {
        val port = importer ?: throw MeetingWav.Failure("audio_import_unsupported")
        val store = boundLong ?: throw MeetingWav.Failure("draft_unavailable")
        if (!resumed || background) throw MeetingWav.Failure("audio_interrupted")
        if (isRecordingBusy() || player != null || segmentReply != null) throw MeetingWav.Failure("busy")
        if (store.exists() || store.sessionId.isNotEmpty() || recorded != null || boundDraft?.exists() == true)
            throw MeetingWav.Failure("draft_exists")
        longFailure?.let { throw MeetingWav.Failure(it) }
        val expected = ++epoch
        importReply = reply
        try {
            port.pick(store) { transaction, error ->
                val valid = !destroyed && expected == epoch && boundLong === store && importReply === reply
                if (importReply === reply) importReply = null
                try {
                    transaction.use {
                        if (!valid) throw MeetingWav.Failure("audio_interrupted")
                        if (error != null) throw MeetingWav.Failure(error)
                        it?.publish()
                    }
                    reply.success(null)
                } catch (failure: MeetingWav.Failure) { reply.error(failure.code) }
                catch (_: Exception) { reply.error("draft_unavailable") }
            }
        } catch (_: Exception) {
            importReply = null
            reply.error("audio_import_unsupported")
        }
    }

    /** 只允许一个有界 WAV 在途。采集线程不等读取，主线程只做快照和最终回执。
     * stop 不撤销已提交的整段；clear、销毁、重新绑定或删除重建后不得回传旧音频。
     */
    private fun readSegment(index: Int, reply: Reply) {
        if (segmentReply != null) throw MeetingWav.Failure("busy")
        val store = boundLong ?: throw MeetingWav.Failure("draft_unavailable")
        longFailure?.let { throw MeetingWav.Failure(it) }
        val reader = store.openSegment(index, capture?.paused == true)
        val generation = epoch
        segmentReply = reply
        try {
            Thread({
                val data = try {
                    Result.success(reader.use { it.wav() })
                } catch (failure: Exception) {
                    Result.failure(failure)
                }
                main.post {
                    segmentReply = null
                    val failure = data.exceptionOrNull()
                    when {
                        destroyed || generation != epoch || boundLong !== store ||
                            store.sessionId != reader.sessionId -> reply.error("audio_interrupted")
                        longFailure != null -> reply.error(longFailure!!)
                        failure is MeetingWav.Failure -> reply.error(failure.code)
                        failure is SecurityException -> reply.error("permission_denied")
                        failure != null -> reply.error("unavailable")
                        else -> reply.success(data.getOrThrow())
                    }
                }
            }, "qxb-segment-reader").start()
        } catch (failure: Exception) {
            segmentReply = null
            reader.close()
            throw failure
        }
    }

    /** Binding is a read-only choice of owner/purpose, never an implicit discard or restore.
     * A loaded player (even paused) and pending system permission keep the old lease busy.
     * Scope is never saved here; the store immediately derives its opaque SHA-256 key.
     */
    private fun bindRecordingDraft(call: MethodCall, reply: Reply) {
        if (isRecordingBusy() || player != null) { reply.error("busy"); return }
        // Failed rebinding must not leave a previous owner's deletion capability installed.
        boundDraft = null
        val args = call.arguments as? Map<*, *>
        val scope = args?.get("scope") as? String
        val purpose = args?.get("purpose") as? String
        val value = args?.get("limitMs")
        val limit = when (value) { is Int -> value.toLong(); is Long -> value; else -> -1L }
        if (args?.keys != setOf("scope", "purpose", "limitMs") || scope == null || purpose == null) {
            reply.error("invalid_audio"); return
        }
        val draft = MeetingRecordingDraft(activity.noBackupFilesDir, scope, purpose, limit)
        // A valid binding remains installed even when read reports draft_corrupt. The caller
        // can then explicitly delete that bound damaged draft, without clearing any other key.
        boundDraft = draft
        recorded = null
        recordingError = null
        val saved = draft.read()
        reply.success(mapOf("available" to (saved != null), "durationMs" to (saved?.durationMs ?: 0L),
            "updatedAtMs" to (saved?.updatedAtMs ?: 0L)))
    }

    private fun requireNoArgs(call: MethodCall) {
        if (call.arguments != null) throw MeetingWav.Failure("invalid_audio")
    }
    private fun longStatus(): Map<String, Any> {
        longFailure?.let { throw MeetingWav.Failure(it) }
        val current = capture?.takeIf { it.longStore != null && !it.stopping }
        return boundLong?.status(current != null, current?.paused == true,
            current != null && longBackground && MeetingMicrophoneService.active) ?: mapOf(
            "sessionId" to "", "available" to false, "segments" to emptyList<Any>(),
            "recording" to false, "paused" to false, "interrupted" to false,
            "durationMs" to 0L, "activeBackground" to false)
    }
    private fun startRecording(reply: Reply, longMode: Boolean = false) {
        if (isRecordingBusy() || player?.isPlaying == true) { reply.error("busy"); return }
        if (!resumed || background) { reply.error("audio_interrupted"); return }
        if (longMode && boundLong?.exists() == true) { reply.error("draft_exists"); return }
        startingLong = longMode
        (if (longMode) null else boundDraft)?.let {
            it.read() // Corrupt or old saved audio is never implicitly replaced or expired.
            if (it.exists()) { reply.error("draft_exists"); return }
        }
        epoch++
        recorded = null
        recordingError = null
        releasePlayback()
        permissionReply = reply
        permissionEpoch = epoch
        if (activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            permissionGranted = true
            beginIfReady()
        } else {
            permissionInFlight = true
            try { activity.requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), PERMISSION_REQUEST) }
            catch (_: Exception) { permissionInFlight = false; finishPermission("unavailable") }
        }
    }

    fun onPermissionResult(requestCode: Int): Boolean {
        if (requestCode != PERMISSION_REQUEST) return false
        permissionInFlight = false
        if (destroyed || permissionEpoch != epoch || permissionReply == null) return true
        permissionGranted = activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (!permissionGranted) finishPermission("permission_denied") else beginIfReady()
        return true
    }

    private fun finishPermission(error: String?) {
        val reply = permissionReply
        permissionReply = null
        permissionGranted = false
        if (error != null && startingLong && capture == null) releaseForeground()
        if (error == null) reply?.success(null) else reply?.error(error)
    }

    private fun cancelPermission() {
        // 系统弹窗可能尚未关闭；保留 inFlight 直到旧回调到达，禁止第二个请求冒领旧回复。
        epoch++
        finishPermission("audio_interrupted")
    }

    private fun beginIfReady() {
        if (destroyed || background || permissionEpoch != epoch || permissionReply == null || !permissionGranted) return
        // 授权结果可能先于 onResume 到达。等待恢复，权限弹窗的 inactive 不是后台取消。
        if (!resumed) return
        if (startingLong && longBackground && !foregroundReady) {
            if (foregroundPending) return
            foregroundPending = true
            val expectedEpoch = epoch
            MeetingMicrophoneService.start(activity, { interrupt(true) }) { granted ->
                foregroundPending = false
                if (destroyed || expectedEpoch != epoch || permissionReply == null || !resumed || background) {
                    MeetingMicrophoneService.stop(activity)
                    if (permissionReply != null) finishPermission("audio_interrupted")
                } else if (!granted) finishPermission("background_unavailable")
                else { foregroundReady = true; beginIfReady() }
            }
            return
        }
        var recorder: AudioRecord? = null
        var file: File? = null
        var writer: MeetingRecordingDraft.Writer? = null
        try {
            val size = AudioRecord.getMinBufferSize(MeetingWav.SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            if (size <= 0) { finishPermission("unsupported"); return }
            if (!acquireFocus()) { finishPermission("audio_interrupted"); return }
            recorder = AudioRecord(MediaRecorder.AudioSource.MIC, MeetingWav.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(size, 6400))
            if (recorder.state != AudioRecord.STATE_INITIALIZED || recorder.sampleRate != MeetingWav.SAMPLE_RATE) {
                throw MeetingWav.Failure("unsupported")
            }
            file = privateFile("record-")
            val draft = if (startingLong) null else boundDraft
            val longStore = if (startingLong) boundLong else null
            writer = draft?.begin()
            longStore?.begin()
            recorder.startRecording()
            if (recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IllegalStateException()
            val current = Capture(recorder, file, epoch, draft, writer,
                if (longStore != null) 7_200_000L else draft?.limitMs ?: MeetingWav.MAX_DURATION_MS, longStore)
            capture = current
            if (Build.VERSION.SDK_INT >= 29) {
                val callback = object : AudioManager.AudioRecordingCallback() {
                    override fun onRecordingConfigChanged(configs: MutableList<AudioRecordingConfiguration>) {
                        if (capture === current && configs.any {
                                it.clientAudioSessionId == current.recorder.audioSessionId && it.isClientSilenced
                            }) interrupt(true)
                    }
                }
                current.callback = callback
                recorder.registerAudioRecordingCallback(activity.mainExecutor, callback)
            }
            Thread({ capturePcm(current) }, "qxb-meeting-pcm").start()
            main.postDelayed(limitRecording, current.limitMs)
            finishPermission(null)
        } catch (failure: Exception) {
            capture = null
            if (startingLong) { try { boundLong?.finish(true) } catch (_: Exception) { }; releaseForeground() }
            try { recorder?.release() } catch (_: Exception) { }
            try { writer?.close() } catch (_: Exception) { }
            file?.delete()
            abandonFocus()
            finishPermission(if (failure is MeetingWav.Failure) failure.code
                else if (failure is SecurityException) "permission_denied" else "unavailable")
        }
    }

    private fun capturePcm(current: Capture) {
        var output: Recorded? = null
        var failure: String? = null
        var cleanupFailure: String? = null
        try {
            RandomAccessFile(current.file, "rw").use { stream ->
                stream.write(ByteArray(44))
                val samples = ShortArray(1600)
                val bytes = ByteArray(samples.size * 2)
                val maxPcm = (current.limitMs * 32L).toInt()
                while (!current.stopping && current.pcmBytes.get() < maxPcm) {
                    synchronized(current.gate) {
                        while (current.paused && !current.stopping) {
                            // 到此才证明旧 read/写帧已经结束；成功回复后暂停时长保持稳定。
                            // 回复还要重验所有权，后台、stop、clear 不能被迟到暂停回执复活。
                            main.post {
                                if (capture === current && current.paused && !current.stopping &&
                                    !current.discard && current.epoch == epoch && !destroyed) {
                                    current.pauseReplies.forEach { it.success(null) }
                                    current.pauseReplies.clear()
                                }
                            }
                            current.gate.wait()
                        }
                    }
                    if (current.stopping) break
                    val count = current.recorder.read(samples, 0, samples.size, AudioRecord.READ_BLOCKING)
                    // AudioRecord.stop 会解除阻塞，可能交付尾帧或负值；手动暂停时
                    // 不把它当系统中断，也不把暂停边界之后的缓冲内容写进有效音频。
                    if (current.paused && !current.stopping) continue
                    if (count <= 0) {
                        if (!current.stopping) { current.interrupted = true; failure = "audio_interrupted" }
                        break
                    }
                    val accepted = minOf(count, (maxPcm - current.pcmBytes.get()) / 2)
                    for (i in 0 until accepted) {
                        bytes[i * 2] = samples[i].toByte()
                        bytes[i * 2 + 1] = (samples[i].toInt() shr 8).toByte()
                    }
                    // Commit before publishing progress. Every hardware read is a bounded
                    // checkpoint, including active capture; a failed durable write terminates
                    // this session and cannot masquerade as a successful temporary WAV.
                    current.writer?.append(bytes, accepted * 2)
                    current.longStore?.append(bytes, accepted * 2)
                    if (current.longStore == null) stream.write(bytes, 0, accepted * 2)
                    current.pcmBytes.addAndGet(accepted * 2)
                }
                if (current.longStore == null && !current.discard && current.pcmBytes.get() > 0) {
                    stream.seek(0)
                    stream.write(MeetingWav.header(current.pcmBytes.get()))
                    stream.setLength(44L + current.pcmBytes.get())
                    stream.seek(0)
                    val wav = ByteArray(stream.length().toInt())
                    stream.readFully(wav)
                    val info = MeetingWav.inspect(wav)
                    output = Recorded(wav, info.durationMs, current.interrupted)
                } else if (current.longStore == null && !current.discard) failure = "audio_interrupted"
            }
        } catch (error: Exception) {
            current.interrupted = true
            failure = if (error is MeetingWav.Failure) error.code else "unavailable"
        }
        finally {
            try { current.recorder.stop() } catch (_: Exception) { }
            if (Build.VERSION.SDK_INT >= 29) {
                try { current.callback?.let { current.recorder.unregisterAudioRecordingCallback(it) } }
                catch (_: Exception) { }
            }
            try { current.recorder.release() } catch (_: Exception) { }
            try { current.longStore?.finish(current.interrupted) }
            catch (_: Exception) { cleanupFailure = "draft_unavailable"; failure = "draft_unavailable" }
            try { current.writer?.close() }
            catch (_: Exception) { failure = "draft_unavailable"; output = null }
            if (current.deleteDraft) {
                try { current.draft?.delete() }
                catch (_: Exception) { cleanupFailure = "draft_unavailable" }
            }
            current.file.delete()
        }
        main.post {
            if (capture === current) {
                capture = null
                if (current.longStore != null) {
                    releaseForeground()
                    if (failure?.startsWith("draft_") == true) {
                        longFailure = failure
                        if (cleanupFailure == null) cleanupFailure = failure
                    }
                }
                main.removeCallbacks(limitRecording)
                abandonFocus()
                current.pauseReplies.forEach { it.error("audio_interrupted") }
                current.pauseReplies.clear()
                if (!destroyed && !current.discard && current.epoch == epoch) {
                    recorded = output?.copy(interrupted = current.interrupted)
                    recordingError = if (output == null) failure ?: "audio_interrupted" else null
                    current.replies.forEach { sendRecorded(it) }
                } else current.replies.forEach { it.error("audio_interrupted") }
                current.replies.clear()
                // clear/discard 的成功回复晚于文件关闭、采集释放和删除；调用方随后
                // 立刻 start 不会撞上上一代写入线程，也不会收到上一代的迟到音频。
                current.cleanupReplies.forEach {
                    if (cleanupFailure == null) it.success(null) else it.error(cleanupFailure!!)
                }
                current.cleanupReplies.clear()
            }
        }
    }

    private fun stopCapture(interrupted: Boolean) {
        val current = capture ?: return
        if (interrupted) current.interrupted = true
        current.stopping = true
        current.pauseReplies.forEach { it.error("audio_interrupted") }
        current.pauseReplies.clear()
        synchronized(current.gate) { current.gate.notifyAll() }
        main.removeCallbacks(limitRecording)
        // stop 解除 READ_BLOCKING；文件与 recorder.release 由读线程的 finally 唯一清理。
        try { current.recorder.stop() } catch (_: Exception) { }
    }

    /** 手动暂停保留同一 WAV 写入会话；停止硬件采集并等待读线程停稳才确认。
     * 暂停不是最终成果，available 仍为 false；stop/后台照常唤醒线程封口。
     * 计时保护只扣已运行时间，暂停期间不消耗五分钟有效录音预算。
     */
    private fun pauseRecording(reply: Reply) {
        val current = capture
        if (current == null || current.stopping) { reply.error("not_recording"); return }
        if (current.paused) {
            if (current.pauseReplies.isEmpty()) reply.success(null) else current.pauseReplies.add(reply)
            return
        }
        current.pauseReplies.add(reply)
        current.remainingNanos = (current.remainingNanos - (System.nanoTime() - current.activeSince)).coerceAtLeast(0L)
        current.paused = true
        main.removeCallbacks(limitRecording)
        try { current.recorder.stop() }
        catch (_: Exception) { stopCapture(true); return }
        // 保留会话焦点监听：暂停期间来电或其他应用抢占也必须终止本段。
        // 硬件已 stop，不采集麦克风；真正 stop/中断/清理时统一释放焦点。
    }

    /** 继续不会重新申请权限或取得新会话；权限、前台、代次和焦点均须仍有效。
     * 主线程先启动硬件，再唤醒同一个写入线程；原缓冲不会被另一个线程并发写入。
     * 任一恢复失败都终止会话并保留已有 PCM，禁止系统回调自动重试。
     */
    private fun resumeRecording(reply: Reply) {
        val current = capture
        if (current == null || current.stopping) { reply.error("not_recording"); return }
        if (current.pauseReplies.isNotEmpty()) { reply.error("busy"); return }
        if (destroyed || ((!resumed || background) && !canContinueLong()) || current.epoch != epoch) {
            stopCapture(true); reply.error("audio_interrupted"); return
        }
        if (activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            stopCapture(true); reply.error("permission_denied"); return
        }
        if (!current.paused) { reply.success(null); return }
        if (current.remainingNanos <= 0L || current.pcmBytes.get() >= current.limitMs * 32L) {
            stopCapture(false); reply.error("not_recording"); return
        }
        try {
            if (!acquireFocus()) throw MeetingWav.Failure("audio_interrupted")
            current.recorder.startRecording()
            if (current.recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IllegalStateException()
            current.activeSince = System.nanoTime()
            synchronized(current.gate) {
                current.paused = false
                current.gate.notifyAll()
            }
            main.postDelayed(limitRecording, (current.remainingNanos + 999_999L) / 1_000_000L)
            reply.success(null)
        } catch (failure: Exception) {
            stopCapture(true)
            abandonFocus()
            reply.error(if (failure is SecurityException) "permission_denied"
                else if (failure is MeetingWav.Failure) failure.code else "unavailable")
        }
    }

    private fun sendRecorded(reply: Reply) {
        val value = recorded
        if (value == null) reply.error(recordingError ?: "not_recording")
        else reply.success(mapOf("bytes" to value.bytes, "durationMs" to value.durationMs, "interrupted" to value.interrupted))
    }

    private fun recordingStatus(): Map<String, Any> {
        val current = capture
        return mapOf("recording" to (current != null && !current.stopping),
            "paused" to (current != null && current.paused && !current.stopping),
            // 16kHz/PCM16/mono 每毫秒 32 字节；进度与最终 WAV 同样向上取整。
            "durationMs" to (current?.pcmBytes?.get()?.toLong()?.let { (it + 31L) / 32L } ?: recorded?.durationMs ?: 0L),
            "interrupted" to (current?.interrupted ?: recorded?.interrupted ?: (recordingError != null)),
            "available" to (recorded != null))
    }

    private fun loadPlayback(call: MethodCall, reply: Reply) {
        if (isRecordingBusy()) { reply.error("busy"); return }
        val args = call.arguments as? Map<*, *>
        val bytes = args?.get("bytes") as? ByteArray
        if (args?.keys != setOf("bytes") || bytes == null) { reply.error("invalid_audio"); return }
        val info = MeetingWav.inspect(bytes)
        releasePlayback()
        var file: File? = null
        var loaded: MediaPlayer? = null
        try {
            file = privateFile("play-")
            file.outputStream().use { it.write(bytes) }
            loaded = MediaPlayer()
            loaded.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            loaded.setDataSource(file.absolutePath) // 路径仅由本桥生成，绝不来自 Dart。
            loaded.prepare()
            loaded.setOnCompletionListener {
                if (player === it) { playbackCompleted = true; abandonFocus() }
            }
            loaded.setOnErrorListener { source, _, _ ->
                if (player === source) { releasePlayback() }
                true
            }
            player = loaded
            playbackFile = file
            playbackDuration = info.durationMs
            playbackCompleted = false
            reply.success(mapOf("durationMs" to playbackDuration))
        } catch (_: Exception) {
            try { loaded?.release() } catch (_: Exception) { }
            file?.delete()
            reply.error("invalid_audio")
        }
    }

    @Suppress("DEPRECATION")
    private fun acquireFocus(): Boolean {
        val result = if (Build.VERSION.SDK_INT >= 26) {
            val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
                .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                .setOnAudioFocusChangeListener(focusListener, main).setAcceptsDelayedFocusGain(false).build()
            focusRequest = request
            audioManager.requestAudioFocus(request)
        } else audioManager.requestAudioFocus(focusListener, AudioManager.STREAM_MUSIC,
            AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
        return result == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    @Suppress("DEPRECATION")
    private fun abandonFocus() {
        try {
            if (Build.VERSION.SDK_INT >= 26) focusRequest?.let { audioManager.abandonAudioFocusRequest(it) }
            else audioManager.abandonAudioFocus(focusListener)
        } catch (_: Exception) { }
        focusRequest = null
    }

    private fun pausePlayback() {
        try { if (player?.isPlaying == true) player?.pause() } catch (_: Exception) { }
        abandonFocus()
    }
    private fun releasePlayback() {
        try { player?.release() } catch (_: Exception) { }
        player = null
        playbackFile?.delete()
        playbackFile = null
        playbackDuration = 0L
        playbackCompleted = false
        abandonFocus()
    }
    private fun discardRecording(reply: Reply? = null, deleteDraft: Boolean = true) {
        cancelPermission()
        recorded = null
        recordingError = null
        val current = capture
        if (current != null) {
            current.discard = true
            // Do not downgrade a prior explicit discard when a later clear/dispose arrives.
            current.deleteDraft = current.deleteDraft || deleteDraft
            current.replies.forEach { pending -> pending.error("audio_interrupted") }
            current.replies.clear()
            if (reply != null) current.cleanupReplies.add(reply)
            stopCapture(true)
        } else {
            if (deleteDraft) boundDraft?.delete()
            reply?.success(null)
        }
    }
    private fun clear(reply: Reply? = null) {
        importReply?.let {
            importReply = null
            importer?.cancel()
            it.error("audio_interrupted")
        }
        // 先结清旧调用；读线程仍负责关闭文件，结束前不接受第二份 WAV。
        segmentReply?.error("audio_interrupted")
        releasePlayback()
        // Retain the committed journal but drop the identity lease immediately. The capture
        // owns its store until its writer has stopped; a later legacy page cannot touch it.
        discardRecording(reply, deleteDraft = false)
        boundDraft = null
        boundLong = null
        longFailure = null
        releaseForeground()
    }
    private fun interrupt(cancelPending: Boolean) {
        if (cancelPending && permissionReply != null) cancelPermission()
        if (capture?.stopping == false) stopCapture(true)
        pausePlayback()
    }

    private fun releaseForeground() {
        foregroundPending = false
        foregroundReady = false
        MeetingMicrophoneService.stop(activity)
    }
    private fun canContinueLong() = capture?.let {
        it.longStore != null && !it.stopping && longBackground && foregroundReady && MeetingMicrophoneService.active
    } == true
    fun onResume() {
        resumed = true; background = false
        if (capture != null && activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) interrupt(true)
        beginIfReady()
    }
    fun onPause() { resumed = false; if (!canContinueLong()) interrupt(cancelPending = false) }
    fun onStop() { background = true; if (!canContinueLong()) interrupt(cancelPending = true) }
    fun onWindowFocusChanged(hasFocus: Boolean) {
        // 权限弹窗自然丢失窗口焦点；尚未采集时不取消该明确点击的授权请求。
        if (!hasFocus && !canContinueLong()) interrupt(cancelPending = false)
    }
    fun dispose() {
        if (destroyed) return
        destroyed = true
        channel.setMethodCallHandler(null)
        clear()
        if (receiverRegistered) {
            try { activity.unregisterReceiver(noisyReceiver) } catch (_: Exception) { }
            receiverRegistered = false
        }
    }
}
