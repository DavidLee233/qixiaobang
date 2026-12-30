package com.example.qixiaobang

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.IBinder
import io.flutter.plugin.common.MethodChannel

/** 只为当前 Flutter 进程提供 dataSync 前台运行时间。没有持久任务、网络、音频或身份。
 * 全部入口使用主线程。一个进程只有一个申请者，必须同时匹配桥实例和租约代号。
 * 系统启动消息另用进程内序号隔离，避免引擎重建后 Dart 从相同的代号重新计数。
 */
class LongMeetingUploadService : Service() {
    private class Lease(
        val owner: LongMeetingUploadBridge,
        val id: Long,
        val serial: Long,
        var reply: MethodChannel.Result?,
    ) {
        var service: LongMeetingUploadService? = null
        val timeout = Runnable { if (reply != null) release(this, interrupted = true) }
    }

    companion object {
        private const val CHANNEL = "qxb_long_meeting_upload"
        private const val NOTIFICATION = 7304
        private const val SERIAL = "qxb.upload.serial"
        private val main = Handler(Looper.getMainLooper())
        private var current: Lease? = null
        private var serial = 0L

        /** 不替用户请求授权。通知总开关或专用渠道关闭时，不启动不可见的上传。 */
        private fun permitted(context: Context): Boolean {
            return try {
                val manager = context.getSystemService(NotificationManager::class.java)
                (Build.VERSION.SDK_INT < 33 ||
                    context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                        PackageManager.PERMISSION_GRANTED) &&
                    manager.areNotificationsEnabled() &&
                    (Build.VERSION.SDK_INT < 26 ||
                        manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE)
            } catch (_: RuntimeException) { false }
        }

        internal fun begin(owner: LongMeetingUploadBridge, id: Long, result: MethodChannel.Result) {
            val activity = owner.activity
            if (current != null || !permitted(activity)) {
                result.success(false)
                return
            }
            val lease = Lease(owner, id, ++serial, result)
            current = lease
            // 防止系统接受启动请求却没有交付 Service；早于 Dart 的十秒等待上限收回。
            main.postDelayed(lease.timeout, 8_000L)
            try {
                val intent = Intent(activity, LongMeetingUploadService::class.java)
                    .putExtra(SERIAL, lease.serial)
                val started = if (Build.VERSION.SDK_INT >= 26) activity.startForegroundService(intent)
                    else activity.startService(intent)
                if (started == null) release(lease, interrupted = true)
            } catch (_: RuntimeException) {
                release(lease, interrupted = true)
            }
        }

        internal fun end(owner: LongMeetingUploadBridge, id: Long) {
            val lease = current ?: return
            if (lease.owner === owner && lease.id == id) release(lease, interrupted = false)
        }

        internal fun recheck(owner: LongMeetingUploadBridge) {
            val lease = current ?: return
            if (lease.owner !== owner) return
            if ((lease.reply != null && !owner.visible) || !permitted(owner.activity)) {
                release(lease, interrupted = true)
            }
        }

        internal fun detach(owner: LongMeetingUploadBridge) {
            current?.takeIf { it.owner === owner }?.let { release(it, interrupted = true) }
        }

        /** 先断开归属再停止和回调，防止销毁重入。未确认的 begin 只回复 false；
         * 已成功的租约异常结束才通知 expired，主动 end 不产生回调。
         */
        private fun release(lease: Lease, interrupted: Boolean, destroying: Boolean = false) {
            if (current !== lease) return
            current = null
            main.removeCallbacks(lease.timeout)
            val pending = lease.reply
            lease.reply = null
            val service = lease.service
            if (!destroying) {
                if (service != null) {
                    try { service.stopForeground(STOP_FOREGROUND_REMOVE) } catch (_: RuntimeException) { }
                    service.stopSelf()
                } else {
                    val activity = lease.owner.activity
                    try { activity.stopService(Intent(activity, LongMeetingUploadService::class.java)) }
                    catch (_: RuntimeException) { /* 迟到的启动消息会自行退出。 */ }
                }
            }
            if (pending != null) pending.success(false)
            else if (interrupted) lease.owner.expired(lease.id)
        }
    }

    private var acceptedStartId = 0

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val lease = current
        if (lease == null) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        // 旧消息既不能确认下一次申请，也不能停止已在运行的新服务。
        if (intent?.getLongExtra(SERIAL, 0L) != lease.serial) return START_NOT_STICKY
        acceptedStartId = startId
        val pending = lease.reply ?: return START_NOT_STICKY
        lease.service = this
        try {
            check(lease.owner.visible && permitted(this))
            val notification = notification()
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            } else startForeground(NOTIFICATION, notification)
        } catch (_: RuntimeException) {
            release(lease, interrupted = true)
            return START_NOT_STICKY
        }
        main.removeCallbacks(lease.timeout)
        lease.reply = null
        pending.success(true)
        return START_NOT_STICKY
    }

    private fun notification(): Notification {
        val builder = if (Build.VERSION.SDK_INT >= 26) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CHANNEL, getString(R.string.long_upload_channel), NotificationManager.IMPORTANCE_LOW)
            )
            Notification.Builder(this, CHANNEL)
        } else Notification.Builder(this)
        val open = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pending = PendingIntent.getActivity(this, NOTIFICATION, open,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        if (Build.VERSION.SDK_INT >= 31) builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        return builder.setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle(getString(R.string.long_upload_title))
            .setContentText(getString(R.string.long_upload_text))
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(pending).setOnlyAlertOnce(true).setOngoing(true).build()
    }

    private fun interrupted(destroying: Boolean = false) {
        val lease = current ?: return
        if (lease.service === this) release(lease, interrupted = true, destroying = destroying)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        if (startId == acceptedStartId) interrupted()
    }

    override fun onTaskRemoved(rootIntent: Intent?) = interrupted()

    override fun onDestroy() {
        interrupted(destroying = true)
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
