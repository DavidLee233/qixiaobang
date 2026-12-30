package com.example.qixiaobang

import android.app.Activity
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel

/** 只在前台接受本次明确申请。与录音权限、分段策略、上传队列完全独立。
 * 引擎、Activity 与 Service 的回调都在主线程串行处理，后台不重新取得租约。
 */
internal class LongMeetingUploadBridge(
    val activity: Activity,
    messenger: BinaryMessenger,
) : MethodChannel.MethodCallHandler {
    private val channel = MethodChannel(messenger, "qxb/long_meeting_upload")
    private var resumed = false
    private var disposed = false
    val visible get() = resumed && !disposed && !activity.isFinishing && !activity.isDestroyed

    init { channel.setMethodCallHandler(this) }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        // StandardMessageCodec 可能把同一个 Dart int 解成 Int 或 Long，拒绝浮点和包装对象。
        val id = when (val value = call.arguments) {
            is Int -> value.toLong()
            is Long -> value
            else -> 0L
        }
        when (call.method) {
            "begin" -> if (id > 0 && visible) LongMeetingUploadService.begin(this, id, result)
                else result.success(false)
            "end" -> {
                if (id > 0) LongMeetingUploadService.end(this, id)
                result.success(null)
            }
            else -> result.notImplemented()
        }
    }

    fun expired(id: Long) {
        // 引擎可能正在分离；通知失败也不能继续持有服务。
        try { channel.invokeMethod("expired", id) } catch (_: RuntimeException) { }
    }

    fun onResume() {
        resumed = true
        LongMeetingUploadService.recheck(this)
    }

    fun onPause() {
        resumed = false
        // 正在等待系统确认时离开前台要撤销，已经成功的租约才允许延续。
        LongMeetingUploadService.recheck(this)
    }

    fun dispose() {
        if (disposed) return
        disposed = true
        LongMeetingUploadService.detach(this)
        channel.setMethodCallHandler(null)
    }
}
