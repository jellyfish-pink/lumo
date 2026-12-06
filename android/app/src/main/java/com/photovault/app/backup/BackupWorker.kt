package com.photovault.app.backup

import android.app.NotificationManager
import android.content.Context
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import androidx.work.CoroutineWorker
import androidx.work.ForegroundInfo
import androidx.work.WorkerParameters
import com.photovault.app.SettingsStore
import com.photovault.app.data.PhotoVaultApi
import com.photovault.app.data.apiCall
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 备份 Worker（WorkManager，v1.14）：
 * 1. 前台服务 + 通知栏实时进度（扫描/上传），避免长时间静默无反馈
 * 2. 扫描 MediaStore（增量按游标；相册改选/上次有失败项时全量补扫）
 * 3. 流式计算 SHA-256（大视频不再整读进内存）
 * 4. 清单三级判定：本地已删镜像过滤 → 服务端墓碑（deleted）→ 库内已有（known）→ 上传
 * 5. 全部成功才推进游标；有失败项标记下次全量重扫，避免丢件
 * 进度同时写入 backup prefs，供设置页轮询展示。
 */
class BackupWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    companion object {
        /** 进程内互斥：同一时刻只跑一个备份（手动点击撞上周期任务时直接跳过）。 */
        private val RUNNING = AtomicBoolean(false)
        const val PROGRESS_NOTIF_ID = 2
    }

    override suspend fun doWork(): Result {
        if (!RUNNING.compareAndSet(false, true)) return Result.success()   // 已有备份在跑
        val api = PhotoVaultApi.fromSettings(applicationContext)
        if (api == null) {
            RUNNING.set(false)
            return Result.failure()
        }
        try {
            setForegroundSafe()
            markStart()
            return try {
                val rescan = SettingsStore.rescanPending(applicationContext)
                // 1) 先廉价查询（只读元数据，不读文件内容）
                val raw = scanMedia(rescan)
                // 2) 按所选相册过滤（只比对路径字符串，几乎零开销）——
                //    没选的相册连指纹都不算，避免"选了 3 个相册却哈希全手机"
                val candidates = filterAlbums(raw)
                prefs.edit().putInt("scan_total", candidates.size).putInt("scan_done", 0).apply()
                // 3) 只对选中的文件流式算指纹
                val hashed = hashEntries(candidates)
                if (hashed.isEmpty()) {
                    if (rescan) SettingsStore.clearRescanPending(applicationContext)
                    markFinish(uploaded = 0, failed = 0)
                    Result.success()
                } else {
                    // 本地已删除镜像：这些连清单都不上报（服务端权威，这里只是省流量）
                    val deletedSet = SettingsStore.deletedHashes(applicationContext)
                    val toCheck = hashed.filter { it.sha256 !in deletedSet }

                    // 清单比对（服务端三级判定）
                    val result = apiCall { api.manifest(toCheck.map {
                        PhotoVaultApi.ManifestItem(it.relPath, it.name, it.size, it.sha256)
                    }) }

                    // 服务端墓碑命中 → 记入本地镜像，之后不再上报
                    if (result.deleted.isNotEmpty()) {
                        SettingsStore.addDeletedHashes(applicationContext, result.deleted)
                    }

                    val toUpload = result.upload.associateBy { it.sha256 }
                    var uploaded = 0
                    var failed = 0
                    val uploadList = hashed.filter {
                        it.sha256 !in deletedSet && it.sha256 !in result.deleted && it.sha256 in toUpload
                    }
                    markUploadPhase(uploadList.size)
                    for (c in uploadList) {
                        markUploadFile(c)
                        try {
                            apiCall { api.upload(applicationContext, c.uri, c.name, c.size,
                                                 c.sha256, c.capturedAtSec, ::onUploadBytes) }
                            uploaded++
                        } catch (e: Exception) {
                            failed++   // 单件失败不中断整批，标记重扫兜底
                        }
                        markUploadProgress(uploaded, failed)
                    }

                    if (rescan) SettingsStore.clearRescanPending(applicationContext)
                    markFinish(uploaded, failed)
                    if (failed > 0) {
                        // 有失败项：标记全量重扫（下次把漏掉的补上），本次不推进游标
                        prefs.edit().putBoolean("rescan_hint", true).apply()
                    } else {
                        advanceCursor()
                    }
                    Result.success()
                }
            } catch (e: Exception) {
                markIdle()
                Result.retry()
            }
        } finally {
            BackupHashCache.flush(applicationContext)
            RUNNING.set(false)
        }
    }

    // ---- 进度上报：通知栏 + prefs（设置页轮询） ----

    private val prefs get() = applicationContext.getSharedPreferences("backup", Context.MODE_PRIVATE)

    private suspend fun setForegroundSafe() = try {
        setForeground(foregroundInfo("准备中…"))
    } catch (e: Exception) {
        // 个别机型后台启动前台服务受限：继续以普通 Worker 跑，进度仍写 prefs
    }

    private fun foregroundInfo(text: String): ForegroundInfo {
        val n = BackupForegroundService.buildNotification(applicationContext, text)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
            ForegroundInfo(PROGRESS_NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else ForegroundInfo(PROGRESS_NOTIF_ID, n)
    }

    private fun notifyBar(text: String) = try {
        val nm = applicationContext.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(PROGRESS_NOTIF_ID, BackupForegroundService.buildNotification(applicationContext, text))
    } catch (e: Exception) { }

    private fun markStart() {
        prefs.edit().putBoolean("running", true)
            .putString("phase", "scan").putInt("scan_done", 0).putInt("scan_total", 0)
            .apply()
    }

    private fun markUploadPhase(total: Int) {
        prefs.edit().putString("phase", "upload")
            .putInt("upload_total", total).putInt("upload_done", 0).apply()
        notifyBar(if (total == 0) "没有需要上传的新文件" else "上传中 0/$total")
    }

    /** 当前正在传的文件（prefs 给设置页展示 + 通知栏带文件名）。 */
    private fun markUploadFile(c: MediaEntry) {
        prefs.edit().putString("upload_file", c.name)
            .putLong("upload_size", c.size).putLong("upload_bytes", 0).apply()
        notifyBar("上传 ${prefs.getInt("upload_done", 0) + 1}/${prefs.getInt("upload_total", 0)}：${c.name}")
    }

    /** 单文件字节进度（onProgress 每 ~1MB 回调；通知栏按 5% 节流刷新）。 */
    private var notifPct = -1
    private fun onUploadBytes(sent: Long, total: Long) {
        prefs.edit().putLong("upload_bytes", sent).apply()
        if (total <= 0) return
        val pct = (sent * 100 / total).toInt()
        if (pct / 5 != notifPct / 5 || sent == total) {
            notifPct = pct
            val idx = prefs.getInt("upload_done", 0)
            val fail = prefs.getInt("upload_failed", 0)
            val tot = prefs.getInt("upload_total", 0)
            val failTxt = if (fail > 0) "（失败 $fail）" else ""
            notifyBar("上传 $idx/$tot$failTxt：${prefs.getString("upload_file", "")} ${pct}%")
        }
    }

    private fun markUploadProgress(uploaded: Int, failed: Int) {
        prefs.edit().putInt("upload_done", uploaded).putInt("upload_failed", failed).apply()
    }

    private fun markFinish(uploaded: Int, failed: Int) {
        markIdle()
        prefs.edit().putLong("last_finish_ms", System.currentTimeMillis())
            .putInt("last_uploaded", uploaded).putInt("last_failed", failed).apply()
        val nm = applicationContext.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.cancel(PROGRESS_NOTIF_ID)
    }

    private fun markIdle() {
        prefs.edit().putBoolean("running", false).putString("phase", "idle").apply()
    }

    // ---- MediaStore 扫描 ----

    data class MediaEntry(
        val uri: Uri, val name: String, val relPath: String, val album: String,
        val size: Long, val sha256: String, val capturedAtSec: Long?,
        val dateModified: Long = 0L,   // 缓存 key 的一部分：文件变了指纹才重算
    )

    private suspend fun filterAlbums(items: List<MediaEntry>): List<MediaEntry> {
        val selected = SettingsStore.backupAlbums(applicationContext)
        if (selected.isEmpty()) return items   // 空 = 全部相册
        // 选择保存的是 RELATIVE_PATH（MediaAlbums 的 key），必须按路径比对；
        // 按 albumName 比会永远错配（v0.9.11 的 bug：选了相册却一个都不上传）
        val sel = selected.map { it.trimEnd('/') }.toSet()
        return items.filter { it.relPath.trimEnd('/') in sel }
    }

    /** 只对过滤后的文件算指纹；带缓存——文件没变直接复用，全量重扫不再重读全部内容。 */
    private suspend fun hashEntries(entries: List<MediaEntry>): List<MediaEntry> =
        entries.mapNotNull { e ->
            val key = "${e.uri}:${e.size}:${e.dateModified}"
            val sha = BackupHashCache.get(applicationContext, key)
                ?: streamSha256(e.uri)?.also { BackupHashCache.put(applicationContext, key, it) }
                ?: return@mapNotNull null   // 读失败（文件被移动等）跳过
            val done = prefs.getInt("scan_done", 0) + 1
            prefs.edit().putInt("scan_done", done).apply()
            if (done % 25 == 0)
                notifyBar("扫描手机文件… $done/${prefs.getInt("scan_total", 0)}")
            e.copy(sha256 = sha)
        }

    private suspend fun scanMedia(fullRescan: Boolean): List<MediaEntry> {
        val ctx = applicationContext
        val prefs = ctx.getSharedPreferences("backup", Context.MODE_PRIVATE)
        // 相册改选后的全量补扫：配置 pending 或上次运行有失败提示
        val forceFull = fullRescan || prefs.getBoolean("rescan_hint", false)
        val lastScan = if (forceFull) 0L else prefs.getLong("last_scan_ms", 0L)
        val out = mutableListOf<MediaEntry>()
        val wantPhotos = SettingsStore.backupPhotos(ctx)
        val wantVideos = SettingsStore.backupVideos(ctx)
        if (!wantPhotos && !wantVideos) return out
        val collections = buildList {
            if (wantPhotos) add(MediaStore.Images.Media.EXTERNAL_CONTENT_URI)
            if (wantVideos) add(MediaStore.Video.Media.EXTERNAL_CONTENT_URI)
        }
        for (collection in collections) {
            val takenCol = if (collection == MediaStore.Images.Media.EXTERNAL_CONTENT_URI)
                MediaStore.Images.ImageColumns.DATE_TAKEN
            else MediaStore.Video.VideoColumns.DATE_TAKEN
            ctx.contentResolver.query(
                collection,
                arrayOf(
                    MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME,
                    MediaStore.MediaColumns.RELATIVE_PATH, MediaStore.MediaColumns.SIZE,
                    MediaStore.MediaColumns.DATE_MODIFIED, takenCol,
                ),
                if (lastScan > 0) "${MediaStore.MediaColumns.DATE_MODIFIED} > ?" else null,
                if (lastScan > 0) arrayOf((lastScan / 1000).toString()) else null,
                MediaStore.MediaColumns.DATE_MODIFIED,
            )?.use { cur ->
                while (cur.moveToNext()) {
                    val id = cur.getLong(0)
                    val name = cur.getString(1) ?: continue
                    val relPath = cur.getString(2) ?: "DCIM/"
                    val size = cur.getLong(3)
                    val dateModified = cur.getLong(4)
                    // 拍摄时间（DATE_TAKEN 毫秒）：部分老视频可能为空 → null 由服务端解析兜底
                    val takenMs = if (cur.isNull(5)) 0L else cur.getLong(5)
                    val capSec = if (takenMs > 0) takenMs / 1000 else null
                    val uri = Uri.withAppendedPath(collection, id.toString())
                    out.add(MediaEntry(uri, name, relPath,
                        albumName(relPath), size, "", capSec, dateModified))
                }
            }
        }
        return out
    }

    /** 相册显示名：目录路径最后一段（DCIM/Camera/ → Camera；根目录 → 相机）。 */
    private fun albumName(relPath: String): String {
        val seg = relPath.trimEnd('/').substringAfterLast('/', "").trim()
        return seg.ifEmpty { "相机" }
    }

    private fun streamSha256(uri: Uri): String? = try {
        applicationContext.contentResolver.openInputStream(uri)?.use { input ->
            val md = MessageDigest.getInstance("SHA-256")
            val buf = ByteArray(1 shl 20)   // 1MB 分块，大视频不进内存
            var n: Int
            while (input.read(buf).also { n = it } > 0) md.update(buf, 0, n)
            md.digest().joinToString("") { "%02x".format(it) }
        }
    } catch (e: Exception) {
        null
    }

    private suspend fun advanceCursor() {
        applicationContext.getSharedPreferences("backup", Context.MODE_PRIVATE)
            .edit().putLong("last_scan_ms", System.currentTimeMillis())
            .putBoolean("rescan_hint", false).apply()
    }
}
