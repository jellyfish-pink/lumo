package com.photovault.app.backup

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import java.util.concurrent.TimeUnit

/**
 * 前台备份服务（dataSync 类型）——Android 后台限制下最稳的常驻方案。
 * 职责：通知栏常驻提示 + 保证进程存活；实际备份由 BackupWorker 执行。
 */
class BackupForegroundService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(NOTIFICATION_ID, buildNotification(this, "自动备份已开启"))
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, buildNotification(this, "自动备份已开启"),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        }
        return START_STICKY
    }

    companion object {
        const val CHANNEL_ID = "photovault_backup"
        const val NOTIFICATION_ID = 1

        fun ensureChannel(ctx: Context) {
            val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                nm.createNotificationChannel(
                    NotificationChannel(CHANNEL_ID, "照片备份", NotificationManager.IMPORTANCE_LOW)
                )
            }
        }

        fun buildNotification(ctx: Context, text: String): Notification {
            ensureChannel(ctx)
            return NotificationCompat.Builder(ctx, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle("拾光集备份")
                .setContentText(text)
                .setOngoing(true)
                .build()
        }
    }
}

/**
 * 调度入口：按策略（Wi-Fi 限定等）注册周期备份任务。
 */
object BackupScheduler {

    /** App 启动时按用户开关恢复调度（KEEP 策略幂等）。 */
    suspend fun ensureScheduled(ctx: Context) {
        if (com.photovault.app.SettingsStore.backupEnabled(ctx)) {
            schedule(ctx, com.photovault.app.SettingsStore.wifiOnly(ctx))
        }
    }

    fun schedule(ctx: Context, wifiOnly: Boolean = true) {
        val constraints = Constraints.Builder()
            .setRequiredNetworkType(if (wifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED)
            .build()
        val request = PeriodicWorkRequestBuilder<BackupWorker>(15, TimeUnit.MINUTES)
            .setConstraints(constraints)
            .build()
        WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(
            "photovault_backup", ExistingPeriodicWorkPolicy.UPDATE, request
        )
    }

    /** 设置页「手动备份」：一次性任务（唯一名 KEEP，排队中重复点击不叠加）。 */
    fun runNow(ctx: Context) {
        val constraints = Constraints.Builder()
            .setRequiredNetworkType(NetworkType.CONNECTED)
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork(
            "photovault_backup_once", androidx.work.ExistingWorkPolicy.KEEP,
            androidx.work.OneTimeWorkRequestBuilder<BackupWorker>()
                .setConstraints(constraints).build()
        )
    }

    fun cancel(ctx: Context) {
        WorkManager.getInstance(ctx).cancelUniqueWork("photovault_backup")
    }
}
