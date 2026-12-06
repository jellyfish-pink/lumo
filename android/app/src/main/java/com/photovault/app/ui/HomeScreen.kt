package com.photovault.app.ui

import android.Manifest
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.provider.MediaStore
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.VolunteerActivism
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import coil.compose.SubcomposeAsyncImage
import com.photovault.app.SettingsStore
import kotlinx.coroutines.launch

// ---- 照片读取权限（Android 13+ 必须运行时申请，否则 MediaStore 查询返回空） ----

private fun mediaPerms(): Array<String> =
    if (Build.VERSION.SDK_INT >= 33)
        arrayOf(Manifest.permission.READ_MEDIA_IMAGES,
                Manifest.permission.READ_MEDIA_VIDEO)
    else
        arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)

/** 照片定位权限：Android 10+ 没有 it 时，系统会在读文件时抹掉 EXIF 里的 GPS（备份丢地点的根因）。 */
private fun mediaLocationPerms(): Array<String> =
    if (Build.VERSION.SDK_INT >= 29)
        arrayOf(Manifest.permission.ACCESS_MEDIA_LOCATION)
    else emptyArray()

/** 通知权限：Android 13+ 运行时申请，用于展示备份进度通知（拒绝也不影响备份本身）。 */
private fun notifPerms(): Array<String> =
    if (Build.VERSION.SDK_INT >= 33)
        arrayOf(Manifest.permission.POST_NOTIFICATIONS)
    else emptyArray()

/** 授权弹窗带的全部权限 = 照片读取 + 照片定位 + 通知（定位被拒只丢地点，不拦备份）。 */
private fun backupPerms(): Array<String> = mediaPerms() + mediaLocationPerms() + notifPerms()

/** 完整授权；Android 14 部分授权（用户选了部分照片）也算有权限。 */
private fun hasMediaPerm(ctx: Context): Boolean =
    mediaPerms().all { ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED }

/** 备份状态（读 backup prefs，由 BackupWorker 写入，设置页 1.5s 轮询展示）。 */
private data class BackupStatus(
    val running: Boolean,
    val phase: String,          // scan / upload / idle
    val scanDone: Int,
    val scanTotal: Int,
    val uploadDone: Int,
    val uploadTotal: Int,
    val uploadFailed: Int,
    val uploadFile: String?,
    val uploadBytes: Long,
    val uploadSize: Long,
    val lastFinishMs: Long,
    val lastUploaded: Int,
    val lastFailed: Int,
)

private fun readBackupStatus(ctx: Context): BackupStatus {
    val p = ctx.getSharedPreferences("backup", Context.MODE_PRIVATE)
    return BackupStatus(
        running = p.getBoolean("running", false),
        phase = p.getString("phase", "idle") ?: "idle",
        scanDone = p.getInt("scan_done", 0),
        scanTotal = p.getInt("scan_total", 0),
        uploadDone = p.getInt("upload_done", 0),
        uploadTotal = p.getInt("upload_total", 0),
        uploadFailed = p.getInt("upload_failed", 0),
        uploadFile = p.getString("upload_file", null),
        uploadBytes = p.getLong("upload_bytes", 0),
        uploadSize = p.getLong("upload_size", 0),
        lastFinishMs = p.getLong("last_finish_ms", 0L),
        lastUploaded = p.getInt("last_uploaded", 0),
        lastFailed = p.getInt("last_failed", 0),
    )
}

private fun formatBytes(b: Long): String = when {
    b >= (1L shl 30) -> "%.1fGB".format(b / (1024f * 1024 * 1024))
    b >= (1L shl 20) -> "%.0fMB".format(b / 1024f / 1024)
    b > 0 -> "%.0fKB".format(b / 1024f)
    else -> ""
}

private fun formatTime(ms: Long): String {
    if (ms <= 0) return ""
    val f = java.text.SimpleDateFormat(
        if (android.text.format.DateUtils.isToday(ms)) "HH:mm" else "MM-dd HH:mm",
        java.util.Locale.getDefault())
    return f.format(java.util.Date(ms))
}

/**
 * 设置页：自动备份 · 备份相册 · 外观主题 · 支持作者 · 重新配对。
 */
@Composable
fun HomeScreen(onUnpair: (() -> Unit)? = null) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()

    // ---- 外观主题 ----
    var theme by remember { mutableStateOf("dark") }
    LaunchedEffect(Unit) { theme = SettingsStore.theme(ctx) }

    // ---- 备份 ----
    var backupOn by remember { mutableStateOf(false) }
    var wifiOnly by remember { mutableStateOf(true) }
    var backupPhotos by remember { mutableStateOf(true) }
    var backupVideos by remember { mutableStateOf(true) }
    var albumSummary by remember { mutableStateOf("全部相册") }
    var deletedCount by remember { mutableIntStateOf(0) }
    var showAlbums by remember { mutableStateOf(false) }
    var backupStatus by remember { mutableStateOf<BackupStatus?>(null) }
    LaunchedEffect(Unit) {
        while (true) {                       // 设置页停留期间轮询备份状态
            backupStatus = readBackupStatus(ctx)
            kotlinx.coroutines.delay(1500)
        }
    }
    LaunchedEffect(Unit) {
        backupOn = SettingsStore.backupEnabled(ctx)
        wifiOnly = SettingsStore.wifiOnly(ctx)
        backupPhotos = SettingsStore.backupPhotos(ctx)
        backupVideos = SettingsStore.backupVideos(ctx)
        deletedCount = SettingsStore.deletedCount(ctx)
        val sel = SettingsStore.backupAlbums(ctx)
        albumSummary = if (sel.isEmpty()) "全部相册"
        else "已选 ${sel.size} 个相册"
    }

    // ---- 支持作者 ----
    var showReward by remember { mutableStateOf(false) }

    // ---- 照片权限：授权成功后接续被拦下的动作 ----
    var pendingEnable by remember { mutableStateOf(false) }   // 开自动备份
    var pendingManual by remember { mutableStateOf(false) }   // 手动备份
    // ---- 后台保活：电池优化白名单（息屏/夜间 Doze 不再冻结备份）----
    val powerMgr = ctx.getSystemService(Context.POWER_SERVICE) as android.os.PowerManager
    var battIgnore by remember {
        mutableStateOf(powerMgr.isIgnoringBatteryOptimizations(ctx.packageName))
    }
    val battLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { battIgnore = powerMgr.isIgnoringBatteryOptimizations(ctx.packageName) }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { res ->
        val granted = hasMediaPerm(ctx) || res.values.any { it }
        if (granted) {
            if (pendingEnable) {
                pendingEnable = false
                backupOn = true
                scope.launch {
                    SettingsStore.setBackupEnabled(ctx, true)
                    com.photovault.app.backup.BackupScheduler.schedule(ctx, wifiOnly)
                    com.photovault.app.backup.BackupScheduler.runNow(ctx)
                }
            }
            if (pendingManual) {
                pendingManual = false
                com.photovault.app.backup.BackupScheduler.runNow(ctx)
                Toast.makeText(ctx, "开始手动备份", Toast.LENGTH_SHORT).show()
            }
        } else {
            pendingEnable = false
            pendingManual = false
            Toast.makeText(ctx, "未授权照片访问权限，无法备份", Toast.LENGTH_LONG).show()
        }
    }

    // 老版本升级上来的用户：照片权限已有、定位权限缺 → 首次进设置页补弹一次（只弹一次，拒绝不拦功能）
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 29 && hasMediaPerm(ctx) &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_MEDIA_LOCATION)
                != PackageManager.PERMISSION_GRANTED) {
            val p = ctx.getSharedPreferences("backup", Context.MODE_PRIVATE)
            if (!p.getBoolean("loc_perm_asked", false)) {
                p.edit().putBoolean("loc_perm_asked", true).apply()
                permLauncher.launch(mediaLocationPerms())
            }
        }
    }

    Column(
        modifier = Modifier.fillMaxSize().padding(24.dp)
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text("设置", style = MaterialTheme.typography.titleLarge)

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("自动备份", style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.weight(1f))
                    Switch(checked = backupOn, onCheckedChange = { on ->
                        if (on && !hasMediaPerm(ctx)) {
                            pendingEnable = true
                            permLauncher.launch(backupPerms())
                        } else {
                            backupOn = on
                            scope.launch {
                                SettingsStore.setBackupEnabled(ctx, on)
                                if (on) {
                                    com.photovault.app.backup.BackupScheduler
                                        .schedule(ctx, wifiOnly)
                                    com.photovault.app.backup.BackupScheduler.runNow(ctx)
                                } else {
                                    com.photovault.app.backup.BackupScheduler.cancel(ctx)
                                }
                            }
                        }
                    })
                }
                Text(if (backupOn) "已开启：接入 Wi-Fi 后每 15 分钟自动备份新照片到电脑"
                     else "开启后自动把手机新照片/视频备份到电脑（手机上的照片不会删除）",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)

                // 实时备份状态
                backupStatus?.let { st ->
                    val msg = when {
                        st.running && st.phase == "scan" ->
                            if (st.scanTotal > 0) "备份进行中：扫描手机文件 ${st.scanDone}/${st.scanTotal}…（首次较慢，算每张照片的指纹）"
                            else "备份进行中：扫描手机文件…（首次较慢，算每张照片的指纹）"
                        st.running && st.phase == "upload" -> {
                            buildString {
                                append("备份进行中：上传 ${st.uploadDone}/${st.uploadTotal}")
                                if (st.uploadFailed > 0)
                                    append("，失败 ${st.uploadFailed}（结束前自动重试标记，下轮补传）")
                                st.uploadFile?.takeIf { it.isNotEmpty() }?.let { f ->
                                    append("　当前：$f")
                                    if (st.uploadSize > 0)
                                        append("（${formatBytes(st.uploadSize)}，${st.uploadBytes * 100 / st.uploadSize}%）")
                                }
                            }
                        }
                        st.lastFinishMs > 0 ->
                            buildString {
                                append("上次备份 ${formatTime(st.lastFinishMs)}：新增 ${st.lastUploaded} 张")
                                if (st.lastFailed > 0) append("，失败 ${st.lastFailed} 张（下次自动补传）")
                            }
                        else -> "尚未备份过；点下方「手动备份一次」开始"
                    }
                    if (st.running && st.phase == "upload" && st.uploadTotal > 0) {
                        LinearProgressIndicator(
                            progress = { st.uploadDone.toFloat() / st.uploadTotal },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    Text(msg,
                        style = MaterialTheme.typography.bodySmall,
                        color = if (st.running) MaterialTheme.colorScheme.primary
                                else MaterialTheme.colorScheme.onSurfaceVariant)
                }

                // 备份范围
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("备份相册", modifier = Modifier.weight(1f))
                    TextButton(onClick = { showAlbums = true }) { Text(albumSummary) }
                }
                if (deletedCount > 0) {
                    Text("· $deletedCount 张已在电脑删除，不再备份（手机照片保持原样）",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }

                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("仅 Wi-Fi 下备份", modifier = Modifier.weight(1f))
                    Switch(checked = wifiOnly, onCheckedChange = { on ->
                        wifiOnly = on
                        scope.launch {
                            SettingsStore.setBackupFlags(ctx, backupPhotos, backupVideos, on)
                            if (backupOn) com.photovault.app.backup.BackupScheduler
                                .schedule(ctx, on)
                        }
                    })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("备份照片", modifier = Modifier.weight(1f))
                    Switch(checked = backupPhotos, onCheckedChange = { on ->
                        backupPhotos = on
                        scope.launch {
                            SettingsStore.setBackupFlags(ctx, on, backupVideos, wifiOnly)
                        }
                    })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("备份视频", modifier = Modifier.weight(1f))
                    Switch(checked = backupVideos, onCheckedChange = { on ->
                        backupVideos = on
                        scope.launch {
                            SettingsStore.setBackupFlags(ctx, backupPhotos, on, wifiOnly)
                        }
                    })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("后台保活")
                        Text(
                            if (battIgnore) "已加入电池优化白名单，息屏后备份不停"
                            else "未开启：息屏后备份会被系统暂停",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    TextButton(onClick = {
                        if (battIgnore) return@TextButton
                        try {
                            battLauncher.launch(
                                android.content.Intent(
                                    android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                    android.net.Uri.parse("package:${ctx.packageName}"))
                            )
                        } catch (e: Exception) {
                            try {
                                ctx.startActivity(android.content.Intent(
                                    android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                            } catch (e2: Exception) { }
                        }
                    }) { Text(if (battIgnore) "已开启" else "去开启") }
                }
                if (!battIgnore)
                    Text("小米手机建议同时在 系统设置→应用设置→拾光集 里开启「自启动」，省电策略选「无限制」",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                Button(
                    onClick = {
                        if (hasMediaPerm(ctx)) {
                            com.photovault.app.backup.BackupScheduler.runNow(ctx)
                            Toast.makeText(ctx, "开始备份", Toast.LENGTH_SHORT).show()
                        } else {
                            pendingManual = true
                            permLauncher.launch(backupPerms())
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("手动备份一次") }
                Text("手动备份与自动备份开关无关：点击即扫描所选相册，把新照片/视频上传到电脑（进度见通知栏）",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("外观", style = MaterialTheme.typography.titleMedium)
                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                    listOf("system" to "跟随系统", "light" to "浅色", "dark" to "深色")
                        .forEachIndexed { i, (value, label) ->
                            SegmentedButton(
                                selected = theme == value,
                                onClick = {
                                    theme = value
                                    scope.launch { SettingsStore.setTheme(ctx, value) }
                                },
                                shape = SegmentedButtonDefaults.itemShape(index = i, count = 3),
                            ) { Text(label) }
                        }
                }
                Text("切换立即生效；「跟随系统」随手机系统的深色模式自动变化",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        // 支持作者：微信赞赏码（仅展示图片，App 不参与任何支付流程）
        OutlinedButton(
            onClick = { showReward = true },
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Outlined.VolunteerActivism, contentDescription = null,
                modifier = Modifier.size(18.dp),
                tint = MaterialTheme.colorScheme.primary)
            Text("  支持作者", color = MaterialTheme.colorScheme.onSurface)
        }

        if (onUnpair != null) {
            OutlinedButton(
                onClick = {
                    scope.launch {
                        SettingsStore.clearPairing(ctx)
                        onUnpair()
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("重新配对 / 切换服务器") }
        }
    }

    if (showReward) {
        RewardDialog(onClose = { showReward = false })
    }
    if (showAlbums) {
        AlbumPickerDialog(
            ctx = ctx,
            onClose = { showAlbums = false },
            onSummaryChange = { albumSummary = it },
        )
    }
}

/** 备份相册多选弹窗：空选 = 全部相册；保存后触发一次全量补扫（新勾选相册的历史照片也会备份）。 */
@Composable
private fun AlbumPickerDialog(ctx: Context, onClose: () -> Unit, onSummaryChange: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var albums by remember { mutableStateOf<List<com.photovault.app.backup.MediaAlbums.Album>?>(null) }
    var selected by remember { mutableStateOf<Set<String>>(emptySet()) }
    var granted by remember { mutableStateOf(hasMediaPerm(ctx)) }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { res ->
        granted = hasMediaPerm(ctx) || res.values.any { it }
    }
    LaunchedEffect(granted) {
        selected = SettingsStore.backupAlbums(ctx)
        albums = if (granted) com.photovault.app.backup.MediaAlbums.list(ctx) else emptyList()
    }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("选择备份相册") },
        text = {
            Column(Modifier.selectableGroup()) {
                when {
                    albums == null -> Row(horizontalArrangement = Arrangement.Center,
                        modifier = Modifier.fillMaxWidth().padding(24.dp)) {
                        CircularProgressIndicator(Modifier.size(28.dp))
                    }
                    albums!!.isEmpty() -> Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 16.dp)) {
                        Text(if (granted) "未读到任何相册（手机里没有照片？）"
                             else "读取相册需要照片访问权限")
                        if (!granted) {
                            TextButton(onClick = { permLauncher.launch(backupPerms()) }) {
                                Text("去授权")
                            }
                        }
                    }
                    else -> Column(
                        modifier = Modifier.verticalScroll(rememberScrollState())
                            .heightIn(max = 360.dp)) {
                        albums!!.forEach { a ->
                            Row(verticalAlignment = Alignment.CenterVertically,
                                modifier = Modifier.fillMaxWidth()
                                    .selectable(
                                        selected = a.key in selected,
                                        role = androidx.compose.ui.semantics.Role.Checkbox,
                                        onClick = {
                                            selected = if (a.key in selected) selected - a.key
                                            else selected + a.key
                                        },
                                    ).padding(vertical = 2.dp)) {
                                Checkbox(checked = a.key in selected, onCheckedChange = null)
                                Text("${a.name}（${a.count}）",
                                    modifier = Modifier.padding(start = 4.dp))
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                scope.launch {
                    SettingsStore.setBackupAlbums(ctx, selected)
                    onSummaryChange(if (selected.isEmpty()) "全部相册"
                                    else "已选 ${selected.size} 个相册")
                    onClose()
                }
            }) { Text("保存") }
        },
        dismissButton = { TextButton(onClick = onClose) { Text("取消") } },
    )
}

/** 打赏弹窗：展示赞赏码 + 一键保存到相册（保存后微信扫一扫从相册识别）。 */
@Composable
private fun RewardDialog(onClose: () -> Unit) {
    val ctx = LocalContext.current
    var savedMsg by remember { mutableStateOf<String?>(null) }

    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("支持作者") },
        text = {
            Column(horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier.fillMaxWidth()) {
                SubcomposeAsyncImage(
                    model = "file:///android_asset/reward_wechat.png",
                    contentDescription = "微信赞赏码",
                    contentScale = ContentScale.Fit,
                    modifier = Modifier.fillMaxWidth().heightIn(max = 320.dp),
                    loading = { CircularProgressIndicator() },
                    error = {
                        Text("赞赏码加载失败", style = MaterialTheme.typography.bodySmall)
                    },
                )
                Text(
                    "保存后打开微信「扫一扫」，从相册选择打赏码即可 · 金额随意",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(top = 12.dp),
                )
                savedMsg?.let {
                    Text(it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.padding(top = 6.dp))
                }
            }
        },
        dismissButton = {
            TextButton(onClick = {
                savedMsg = saveRewardCode(ctx)
            }) {
                Icon(Icons.Outlined.Download, contentDescription = null,
                    modifier = Modifier.size(16.dp))
                Text(" 保存打赏码")
            }
        },
        confirmButton = {
            TextButton(onClick = onClose) { Text("关闭") }
        },
    )
}

/** 把内置赞赏码图片保存到系统相册 Pictures/Lumo。 */
private fun saveRewardCode(ctx: Context): String = try {
    val bmp = ctx.assets.open("reward_wechat.png").use { BitmapFactory.decodeStream(it) }
        ?: return "读取打赏码失败"
    val values = ContentValues().apply {
        put(MediaStore.Images.Media.DISPLAY_NAME, "photovault_reward_code.png")
        put(MediaStore.Images.Media.MIME_TYPE, "image/png")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
            put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Lumo")
    }
    val uri = ctx.contentResolver.insert(
        MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
        ?: return "保存失败（系统拒绝写入）"
    ctx.contentResolver.openOutputStream(uri)?.use { out ->
        bmp.compress(Bitmap.CompressFormat.PNG, 100, out)
    }
    bmp.recycle()
    "✓ 已保存到相册 Pictures/Lumo"
} catch (e: Exception) {
    "保存失败：${e.message ?: "未知错误"}"
}
