package com.example.qixiaobang

import android.app.Activity
import android.content.Intent
import android.content.res.AssetFileDescriptor
import android.net.Uri
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import java.io.IOException

/** 只有系统选择结果能提供输入能力。一次性读取，不持久化 URI 授权，不申请媒体库权限。
 * 请求编号按进程分配，退出页面后旧选择结果不能交给下一次导入。选择器自身会暂停 Activity，
 * 因此只有桥的 clear、销毁或工作超时撤销任务，不把 onPause/onStop 当作取消。
 */
internal class MeetingAudioPicker(private val activity: Activity) : MeetingAudioBridge.Importer {
    companion object {
        private var nextCode = 0x4000
        private const val TIMEOUT_MS = 10 * 60_000L
    }

    private val main = Handler(Looper.getMainLooper())
    private var active: Job? = null

    override fun pick(store: MeetingLongRecordingStore, done: (MeetingLongRecordingStore.Import?, String?) -> Unit) {
        if (activity.isFinishing || activity.isDestroyed || active != null) AudioImport.fail("busy")
        if (nextCode > 0xffff) AudioImport.fail(AudioImport.UNSUPPORTED)
        val job = Job(nextCode++, store, done)
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "audio/*"
            putExtra(Intent.EXTRA_LOCAL_ONLY, true)
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        active = job
        try { activity.startActivityForResult(intent, job.code) }
        catch (_: Exception) { finish(job, null, AudioImport.UNSUPPORTED) }
    }

    fun onResult(code: Int, result: Int, data: Intent?): Boolean {
        val job = active
        if (job == null || job.code != code || job.worker != null) return false
        val uri = data?.data
        val clips = data?.clipData
        when {
            result == Activity.RESULT_CANCELED -> finish(job, null, null)
            result != Activity.RESULT_OK || uri == null || uri.scheme != "content" ||
                uri.authority.isNullOrBlank() || (clips != null &&
                    (clips.itemCount != 1 || clips.getItemAt(0).uri != uri)) ->
                finish(job, null, AudioImport.INVALID)
            else -> {
                job.deadline = SystemClock.elapsedRealtime() + TIMEOUT_MS
                main.postDelayed(job.timeout, TIMEOUT_MS)
                try {
                    job.worker = Thread({ job.run(uri) }, "qxb-audio-import").also { it.start() }
                } catch (_: Exception) { finish(job, null, AudioImport.INVALID) }
            }
        }
        return true
    }

    private fun finish(job: Job, transaction: MeetingLongRecordingStore.Import?, error: String?) {
        if (active !== job) {
            transaction?.close()
            return
        }
        active = null
        main.removeCallbacks(job.timeout)
        val code = when {
            activity.isFinishing || activity.isDestroyed -> "audio_interrupted"
            SystemClock.elapsedRealtime() >= job.deadline -> AudioImport.TIMEOUT
            else -> error
        }
        job.done(transaction, code)
    }

    override fun cancel() {
        val job = active ?: return
        active = null
        main.removeCallbacks(job.timeout)
        job.abort()
    }

    private inner class Job(
        val code: Int,
        val store: MeetingLongRecordingStore,
        val done: (MeetingLongRecordingStore.Import?, String?) -> Unit,
    ) {
        var worker: Thread? = null
        var deadline = Long.MAX_VALUE
        private val signal = CancellationSignal()
        @Volatile private var cancelled = false
        @Volatile private var descriptor: AssetFileDescriptor? = null
        val timeout = Runnable {
            if (active === this) {
                abort()
                finish(this, null, AudioImport.TIMEOUT)
            }
        }

        fun abort() {
            cancelled = true
            val thread = worker ?: return
            thread.interrupt()
            // 提供方可能正在阻塞 open/read；取消 IPC 及关闭管道不得阻塞界面或新页面的清理。
            Thread({
                try { signal.cancel() } catch (_: Exception) { }
                try { descriptor?.close() } catch (_: Exception) { }
            }, "qxb-audio-import-cancel").start()
        }

        private fun checkActive() {
            if (cancelled || Thread.currentThread().isInterrupted) AudioImport.fail("audio_interrupted")
            if (SystemClock.elapsedRealtime() >= deadline) AudioImport.fail(AudioImport.TIMEOUT)
        }

        fun run(uri: Uri) {
            var transaction: MeetingLongRecordingStore.Import? = null
            var error: String? = null
            try {
                checkActive()
                val stage = store.beginImport()
                transaction = stage
                val asset = activity.contentResolver.openAssetFileDescriptor(uri, "r", signal)
                    ?: AudioImport.fail()
                asset.use {
                    descriptor = it
                    checkActive()
                    val length = it.length
                    it.createInputStream().use { stream ->
                        AudioImport.copy(stream, length, stage.source, ::checkActive)
                    }
                }
                descriptor = null
                checkActive()
                stage.decode { append -> MeetingAudioDecoder(::checkActive).decode(stage.source, append) }
                checkActive()
            } catch (failure: MeetingWav.Failure) {
                error = failure.code
            } catch (_: IOException) {
                error = AudioImport.INVALID
            } catch (_: Exception) {
                error = AudioImport.INVALID
            } finally {
                descriptor = null
                if (error != null || cancelled) {
                    transaction?.close()
                    transaction = null
                }
                val completed = transaction
                if (!main.post { finish(this, completed, error) }) completed?.close()
            }
        }
    }
}
