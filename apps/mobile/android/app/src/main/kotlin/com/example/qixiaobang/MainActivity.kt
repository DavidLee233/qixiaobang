package com.example.qixiaobang

import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build

/** 只负责系统通知能力，不接收来源正文、账户、URL 或服务器凭据。
 * Flutter 先通过已登录接口核对通知，再主动申请系统授权；拒绝时不影响站内记录。
 * 此桥不实现云端推送接收，不宣称应用关闭后能够收到通知。
 */
class MainActivity : FlutterActivity() {
    private val channelId = "qxb_updates"
    private var permissionReply: MethodChannel.Result? = null
    private var meetingAudio: MeetingAudioBridge? = null
    private var audioImport: MeetingAudioPicker? = null
    private var meetingUpload: LongMeetingUploadBridge? = null

    private fun manager() = getSystemService(NotificationManager::class.java)

    private fun permitted(): Boolean =
        (Build.VERSION.SDK_INT < 33 ||
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) &&
            manager().areNotificationsEnabled() &&
            // 任务提醒渠道可被单独禁用。此时 notify 也可能正常返回，不能据此报成功。
            (Build.VERSION.SDK_INT < 26 ||
                manager().getNotificationChannel(channelId)?.importance != NotificationManager.IMPORTANCE_NONE)

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        meetingAudio?.dispose()
        audioImport = MeetingAudioPicker(this)
        meetingAudio = MeetingAudioBridge(this, flutterEngine.dartExecutor.binaryMessenger, audioImport)
        meetingUpload?.dispose()
        meetingUpload = LongMeetingUploadBridge(this, flutterEngine.dartExecutor.binaryMessenger)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "qxb/native_notifications")
            .setMethodCallHandler { call, reply ->
                when (call.method) {
                    "permission" -> reply.success(permitted())
                    "requestPermission" -> {
                        // 已有运行时权限但系统或渠道关闭时，重复弹窗不能解除该设置。
                        if (Build.VERSION.SDK_INT < 33 ||
                            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
                            reply.success(permitted())
                        else if (permissionReply != null) reply.error("busy", "授权请求正在处理", null)
                        else {
                            permissionReply = reply
                            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 7301)
                        }
                    }
                    "clear" -> { manager().cancelAll(); reply.success(null) }
                    "show" -> {
                        // tag 只用于同一通知幂等覆盖，禁止把任意输入放到锁屏文字或跳转中。
                        val tag = call.argument<String>("id")
                        if (tag == null || !Regex("[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}").matches(tag)) {
                            reply.error("invalid_id", "通知编号无效", null)
                        } else if (!permitted()) reply.success(false)
                        else {
                            if (Build.VERSION.SDK_INT >= 26) {
                                manager().createNotificationChannel(NotificationChannel(
                                    channelId, "企小帮任务提醒", NotificationManager.IMPORTANCE_DEFAULT))
                            }
                            val open = Intent(this, MainActivity::class.java).apply {
                                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                            }
                            val pending = PendingIntent.getActivity(this, 0, open,
                                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
                            val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, channelId)
                                else Notification.Builder(this)
                            val notification = builder
                                .setSmallIcon(android.R.drawable.ic_dialog_info)
                                .setContentTitle("企小帮")
                                .setContentText("你有一条新提醒，请打开应用查看。")
                                .setVisibility(Notification.VISIBILITY_PRIVATE)
                                .setOnlyAlertOnce(true).setAutoCancel(true)
                                .setContentIntent(pending).build()
                            try {
                                manager().notify(tag, 1, notification)
                                reply.success(true)
                            } catch (_: SecurityException) { reply.success(false) }
                        }
                    }
                    else -> reply.notImplemented()
                }
            }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (audioImport?.onResult(requestCode, resultCode, data) == true) return
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (meetingAudio?.onPermissionResult(requestCode) == true) return
        if (requestCode == 7301) {
            permissionReply?.success(permitted())
            permissionReply = null
        }
    }

    override fun onDestroy() {
        meetingUpload?.dispose()
        meetingUpload = null
        meetingAudio?.dispose()
        meetingAudio = null
        audioImport = null
        permissionReply?.success(false)
        permissionReply = null
        super.onDestroy()
    }

    override fun onResume() {
        super.onResume()
        meetingAudio?.onResume()
        meetingUpload?.onResume()
    }
    override fun onPause() {
        meetingUpload?.onPause()
        meetingAudio?.onPause()
        super.onPause()
    }
    override fun onStop() { meetingAudio?.onStop(); super.onStop() }
    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        meetingAudio?.onWindowFocusChanged(hasFocus)
    }

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        meetingUpload?.dispose()
        meetingUpload = null
        meetingAudio?.dispose()
        meetingAudio = null
        audioImport = null
        super.cleanUpFlutterEngine(flutterEngine)
    }
}
