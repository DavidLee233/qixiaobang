package com.example.qixiaobang

import android.Manifest
import android.app.Activity
import android.app.Service
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import java.lang.ref.WeakReference

/** Visible microphone foreground lease, started only by an already visible Activity after
 * explicit microphone/background consent. It never restores a recorder or contains identity,
 * audio, scope, credentials, paths or networking. A successful startForeground, not merely
 * startForegroundService, is the acknowledgement required before background continuation.
 * Task removal, service destruction and the notification stop action terminate capture.
 */
class MeetingMicrophoneService : Service() {
    companion object {
        private const val CHANNEL = "qxb_microphone"
        private const val STOP = "qxb.microphone.STOP"
        private var instance: MeetingMicrophoneService? = null
        private var owner: WeakReference<Activity>? = null
        private var ready: ((Boolean) -> Unit)? = null
        private var interrupted: (() -> Unit)? = null
        val active: Boolean get() = instance != null

        fun start(activity: Activity, onInterrupted: () -> Unit, callback: (Boolean) -> Unit) {
            val manager = activity.getSystemService(NotificationManager::class.java)
            if ((Build.VERSION.SDK_INT >= 33 && activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) ||
                !manager.areNotificationsEnabled() || (Build.VERSION.SDK_INT >= 26 &&
                manager.getNotificationChannel(CHANNEL)?.importance == NotificationManager.IMPORTANCE_NONE)) {
                callback(false); return
            }
            // A late cleanup from a destroyed Activity must never stop another owner's lease.
            if (owner?.get() != null && owner?.get() !== activity) { callback(false); return }
            owner = WeakReference(activity)
            interrupted = onInterrupted
            if (active) { callback(true); return }
            ready = callback
            try {
                val intent = Intent(activity, MeetingMicrophoneService::class.java)
                if (Build.VERSION.SDK_INT >= 26) activity.startForegroundService(intent) else activity.startService(intent)
            } catch (_: Exception) { ready = null; interrupted = null; owner = null; callback(false) }
        }
        fun stop(activity: Activity) {
            if (owner?.get() !== activity) return
            owner = null
            ready = null; interrupted = null
            instance = null
            activity.stopService(Intent(activity, MeetingMicrophoneService::class.java))
        }
    }
    override fun onCreate() {
        super.onCreate()
        val callback = ready; ready = null
        if (callback == null) { stopSelf(); return }
        try {
            val manager = getSystemService(NotificationManager::class.java)
            if (Build.VERSION.SDK_INT >= 26) manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "麦克风录音", NotificationManager.IMPORTANCE_LOW))
            val stop = PendingIntent.getService(this, 0, Intent(this, MeetingMicrophoneService::class.java).setAction(STOP),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL) else Notification.Builder(this)
            val notification = builder.setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("企小帮").setContentText("麦克风录音进行中，点击停止可结束录音。")
                .setVisibility(Notification.VISIBILITY_PUBLIC).setOngoing(true).setOnlyAlertOnce(true)
                .addAction(android.R.drawable.ic_media_pause, "停止录音", stop).build()
            if (Build.VERSION.SDK_INT >= 29) startForeground(7303, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
            else startForeground(7303, notification)
            instance = this; callback(true)
        } catch (_: Exception) { callback(false); stopSelf() }
    }
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP) { interrupted?.invoke(); stopSelf() }
        return START_NOT_STICKY
    }
    override fun onTaskRemoved(rootIntent: Intent?) { interrupted?.invoke(); stopSelf() }
    override fun onDestroy() {
        if (instance === this) { instance = null; owner = null; interrupted?.invoke(); interrupted = null }
        super.onDestroy()
    }
    override fun onBind(intent: Intent?): IBinder? = null
}
