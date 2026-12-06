package com.photovault.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.material.icons.outlined.VisibilityOff
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.OpenInNew
import androidx.compose.material.icons.outlined.RotateRight
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.photovault.app.data.Downloader
import com.photovault.app.data.PhotoVaultApi
import kotlinx.coroutines.launch
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * 全屏查看器：左右滑动切换、双指缩放/拖动、双击放大、旋转、
 * 显示拍摄时间/地点；视频用内置 ExoPlayer 流式播放（边下边播、可拖进度）。
 * 操作：❤️ 加入相册（收藏=内置相册，多选清单）· ⬇️ 下载到手机相册 ·
 * 🗑 删除索引 · ⤴️ 用其他应用打开。
 */
@Composable
fun PhotoViewer(api: PhotoVaultApi,
                assets: List<PhotoVaultApi.LibraryAsset>,
                initialIndex: Int,
                onDeleted: (() -> Unit)? = null,
                onClose: () -> Unit) {
    val pagerState = rememberPagerState(initialPage = initialIndex) { assets.size }
    var showDetail by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current

    // ℹ️ 详情：展开时拉取全量字段（EXIF/GPS/尺寸），翻页自动刷新
    var detailJson by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(showDetail, pagerState.currentPage) {
        if (!showDetail) { detailJson = null; return@LaunchedEffect }
        val a = assets.getOrNull(pagerState.currentPage) ?: return@LaunchedEffect
        detailJson = try { api.assetDetail(a.id) } catch (_: Exception) { null }
    }

    // 当前照片状态（收藏切换/删除后即时更新）
    var favState by remember { mutableStateOf(assets.map { it.favorite }) }
    var hiddenState by remember { mutableStateOf(assets.map { it.hidden }) }
    var pending by remember { mutableStateOf<String?>(null) }     // 操作提示
    var confirmDelete by remember { mutableStateOf<String?>(null) } // 待删除的 assetId
    var showUnlock by remember { mutableStateOf(false) }          // 隐私解锁对话框
    var pendingUnlockAction by remember { mutableStateOf<(suspend () -> Unit)?>(null) }

    /** 隐藏/解除隐藏当前照片（需已解锁隐私空间）。 */
    suspend fun doHide(assetId: String, value: Boolean) {
        try {
            api.hideAsset(assetId, value)
            val idx = pagerState.currentPage
            if (idx in hiddenState.indices) {
                hiddenState = hiddenState.toMutableList().also { it[idx] = value }
            }
            pending = if (value) "已隐藏（隐私空间可见）" else "已解除隐藏"
            onDeleted?.invoke()   // 数据变化 → 外层刷新网格
        } catch (e: Exception) {
            pending = e.message ?: "操作失败"
        }
    }

    // 加入相册对话框状态
    var showAlbumPicker by remember { mutableStateOf(false) }
    var albumPickList by remember { mutableStateOf<List<PhotoVaultApi.Album>?>(null) }
    var albumMemberIds by remember { mutableStateOf<Set<String>>(emptySet()) }

    fun currentAsset(): PhotoVaultApi.LibraryAsset? = assets.getOrNull(pagerState.currentPage)

    /** 打开加入相册对话框：拉取全部相册 + 当前照片的归属。 */
    fun openAlbumPicker() {
        val a = currentAsset() ?: return
        scope.launch {
            try {
                val albums = api.albums()
                val member = api.assetAlbums(a.id).map { it.id }.toSet()
                albumPickList = albums
                albumMemberIds = member
                showAlbumPicker = true
            } catch (e: Exception) {
                pending = "加载失败：${e.message ?: "网络错误"}"
            }
        }
    }

    /** 勾选/取消一个相册（收藏相册 = 收藏切换）。 */
    fun toggleAlbumPick(albumId: String) {
        val a = currentAsset() ?: return
        val adding = albumId !in albumMemberIds
        scope.launch {
            try {
                if (adding) api.addToAlbum(albumId, a.id) else api.removeFromAlbum(albumId, a.id)
                albumMemberIds = if (adding) albumMemberIds + albumId
                                 else albumMemberIds - albumId
                if (albumId == PhotoVaultApi.FAV_ALBUM_ID) {
                    favState = favState.toMutableList()
                        .also { if (pagerState.currentPage < it.size) it[pagerState.currentPage] = adding }
                }
            } catch (e: Exception) {
                pending = "操作失败：${e.message ?: "网络错误"}"
            }
        }
    }

    // ---- 缩放/拖动/旋转状态（翻页自动复位） ----
    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    var rotation by remember { mutableIntStateOf(0) }

    // 系统返回：放大状态先复位缩放，否则关闭查看器
    androidx.activity.compose.BackHandler {
        if (scale > 1f) { scale = 1f; offset = Offset.Zero } else onClose()
    }

    LaunchedEffect(pagerState.currentPage) {
        scale = 1f; offset = Offset.Zero; rotation = 0
    }

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        HorizontalPager(
            state = pagerState,
            modifier = Modifier.fillMaxSize(),
            // 放大状态下禁用翻页，让单指拖动用于移动图片
            userScrollEnabled = scale <= 1f,
        ) { page ->
            val asset = assets[page]
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                if (asset.mediaType == "video") {
                    // 视频：内置 ExoPlayer 流式播放（边下边播、可拖进度），
                    // 封面作加载占位（与播放器同款底部让位，避免露出重影）；
                    // 非当前页自动暂停
                    AsyncImage(
                        model = ImageRequest.Builder(LocalContext.current)
                            .data(api.thumbUrl(asset.id, "large")).build(),
                        contentDescription = null,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxSize()
                            .navigationBarsPadding()
                            .padding(bottom = 64.dp),
                    )
                    VideoPlayer(api, asset.id,
                        playing = page == pagerState.currentPage,
                        // 底部让位：避免播放器控制条与底部操作按钮条重叠
                        modifier = Modifier.fillMaxSize()
                            .navigationBarsPadding()
                            .padding(bottom = 64.dp))
                } else {
                // 原片加载中先显示大缩略图占位，完成后无缝切换为原片
                coil.compose.SubcomposeAsyncImage(
                    model = ImageRequest.Builder(LocalContext.current)
                        .data(api.fileUrl(asset.id))
                        .crossfade(true)
                        .build(),
                    contentDescription = asset.name,
                    contentScale = ContentScale.Fit,
                    modifier = Modifier
                        .fillMaxSize()
                        // 双击：1x ↔ 2.5x
                        .pointerInput(page) {
                            detectTapGestures(onDoubleTap = {
                                if (scale > 1f) {
                                    scale = 1f; offset = Offset.Zero
                                } else {
                                    scale = 2.5f; offset = Offset.Zero
                                }
                            })
                        }
                        // 双指捏合缩放；放大后单指拖动
                        .pointerInput(page) {
                            awaitEachGesture {
                                awaitFirstDown(requireUnconsumed = false)
                                var transforming = scale > 1f
                                do {
                                    val event = awaitPointerEvent()
                                    val pressed = event.changes.filter { it.pressed }
                                    if (pressed.size >= 2) transforming = true
                                    if (transforming && pressed.isNotEmpty()) {
                                        if (pressed.size >= 2) {
                                            val newScale =
                                                (scale * event.calculateZoom()).coerceIn(1f, 6f)
                                            scale = newScale
                                            if (newScale > 1f) offset += event.calculatePan()
                                            else offset = Offset.Zero
                                        } else {
                                            offset += pressed.first().positionChange()
                                        }
                                        // 粗略钳制，防止图片拖出屏幕太远
                                        val max = 2000f * (scale - 1f)
                                        offset = Offset(
                                            offset.x.coerceIn(-max, max),
                                            offset.y.coerceIn(-max, max))
                                        event.changes.forEach { c ->
                                            if (c.positionChange() != Offset.Zero) c.consume()
                                        }
                                    }
                                } while (event.changes.any { it.pressed })
                                if (scale <= 1.01f) { scale = 1f; offset = Offset.Zero }
                            }
                        }
                        .graphicsLayer {
                            scaleX = scale; scaleY = scale
                            translationX = offset.x; translationY = offset.y
                            rotationZ = rotation.toFloat()
                        },
                    loading = {
                        AsyncImage(
                            model = ImageRequest.Builder(LocalContext.current)
                                .data(api.thumbUrl(asset.id, "large")).build(),
                            contentDescription = null,
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    },
                )
                }
            }
        }

        // 顶栏：渐变蒙层 + 矢量图标（返回 / 页码 / 收藏 / 详情），对齐相册类 App
        Box(Modifier.fillMaxWidth()
            .background(Brush.verticalGradient(
                0f to Color.Black.copy(alpha = 0.55f),
                1f to Color.Transparent))) {
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().statusBarsPadding()
                    .padding(horizontal = 2.dp, vertical = 2.dp)) {
                IconButton(onClick = onClose) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回",
                        tint = Color.White)
                }
                Spacer(Modifier.weight(1f))
                Text("${pagerState.currentPage + 1} / ${assets.size}",
                    color = Color.White.copy(alpha = 0.85f), fontSize = 13.sp,
                    modifier = Modifier.padding(end = 4.dp))
                // ❤️ 加入相册（收藏=内置相册，红心=已收藏）
                IconButton(onClick = { openAlbumPicker() }) {
                    Icon(
                        if (favState.getOrNull(pagerState.currentPage) == true)
                            Icons.Filled.Favorite else Icons.Outlined.FavoriteBorder,
                        contentDescription = "加入相册",
                        tint = if (favState.getOrNull(pagerState.currentPage) == true)
                            Color(0xFFE4756B) else Color.White)
                }
                IconButton(onClick = { showDetail = !showDetail }) {
                    Icon(Icons.Outlined.Info, contentDescription = "详情", tint = Color.White)
                }
            }
        }

        // 底部：操作按钮条（旋转/下载/其他应用打开/删除）+ 可展开详情 + 操作提示
        Column(Modifier.align(Alignment.BottomCenter).fillMaxWidth()) {
            pending?.let { msg ->
                Text(msg, color = Color(0xFFFFE082), fontSize = 12.sp,
                    modifier = Modifier.padding(start = 12.dp, bottom = 4.dp)
                        .background(Color(0x66000000), RoundedCornerShape(6.dp))
                        .padding(horizontal = 10.dp, vertical = 4.dp))
                LaunchedEffect(msg) {
                    kotlinx.coroutines.delay(3000)
                    if (pending == msg) pending = null
                }
            }
            if (showDetail) {
                val d = detailJson
                Column(Modifier.fillMaxWidth().background(Color(0xB3000000))
                    .padding(horizontal = 16.dp, vertical = 10.dp)
                    .heightIn(max = 340.dp).verticalScroll(rememberScrollState())) {
                    if (d == null) {
                        Text("加载详情中…", color = Color(0xFFCCCCCC), fontSize = 12.sp)
                    } else {
                        DetailRow("文件", d.str("name") ?: "—")
                        val place = listOfNotNull(d.str("place_poi"), d.str("place_city"))
                            .joinToString(" · ")
                        val cap = d.str("captured_at")?.let { formatDateTime(it) } ?: "未知"
                        DetailRow("拍摄", cap + if (place.isNotEmpty()) " · $place" else "")
                        val w = d.num("width")?.toInt(); val h = d.num("height")?.toInt()
                        if (w != null && h != null && w > 0 && h > 0) {
                            val mp = w.toDouble() * h / 1_000_000
                            val mpStr = if (mp >= 1) "%.1f".format(mp) + "MP" else "%.2f".format(mp) + "MP"
                            DetailRow("尺寸", "$w × $h（$mpStr）")
                        }
                        d.num("size")?.let { DetailRow("大小", formatSize(it.toLong())) }
                        d.str("camera_model")?.let { DetailRow("相机", it) }
                        val exif = listOfNotNull(
                            d.num("focal_length")?.let { "%.1f".format(it) + "mm" },
                            d.num("f_number")?.let { "f/" + "%.1f".format(it).removeSuffix(".0") },
                            d.num("exposure")?.let { formatExposure(it) },
                            d.num("iso")?.takeIf { it > 0 }?.let { "ISO ${it.toInt()}" },
                        ).joinToString(" · ")
                        if (exif.isNotEmpty()) DetailRow("参数", exif)
                        if (d.str("media_type") == "video") {
                            d.num("duration_s")?.let { DetailRow("时长", formatDuration(it)) }
                        }
                        val lat = d.num("gps_lat"); val lon = d.num("gps_lon")
                        if (lat != null && lon != null && lat != 0.0) {
                            DetailRow("GPS", "%.5f, %.5f".format(lat, lon))
                        }
                        d.str("folder")?.let { DetailRow("路径", it) }
                    }
                }
            }
            // 底部操作条：渐变蒙层 + 图标带标签（旋转/下载/打开/删除），Google Photos 式
            Box(Modifier.fillMaxWidth()
                .background(Brush.verticalGradient(
                    0f to Color.Transparent,
                    1f to Color.Black.copy(alpha = 0.60f)))) {
                Row(Modifier.fillMaxWidth().navigationBarsPadding()
                    .padding(vertical = 6.dp),
                    horizontalArrangement = Arrangement.SpaceEvenly) {
                    ViewerAction(Icons.Outlined.RotateRight, "旋转") {
                        rotation = (rotation + 90) % 360
                    }
                    ViewerAction(Icons.Outlined.Download, "下载") {
                        val a = currentAsset() ?: return@ViewerAction
                        scope.launch {
                            pending = "正在下载…"
                            pending = Downloader.saveToGallery(
                                ctx, api, a.id, a.name, a.mediaType == "video")
                        }
                    }
                    ViewerAction(Icons.Outlined.OpenInNew, "打开") {
                        val a = currentAsset() ?: return@ViewerAction
                        scope.launch {
                            pending = "正在准备原片…"
                            pending = Downloader.openWith(ctx, api, a.id, a.name)
                        }
                    }
                    ViewerAction(
                        if (hiddenState.getOrNull(pagerState.currentPage) == true)
                            Icons.Outlined.Visibility else Icons.Outlined.VisibilityOff,
                        if (hiddenState.getOrNull(pagerState.currentPage) == true) "解除隐藏" else "隐藏"
                    ) {
                        val a = currentAsset() ?: return@ViewerAction
                        val curHidden = hiddenState.getOrNull(pagerState.currentPage) == true
                        if (!PhotoVaultApi.PrivacySession.unlocked) {
                            // 未解锁：先弹密码框，成功后继续执行
                            pendingUnlockAction = { scope.launch { doHide(a.id, !curHidden) } }
                            showUnlock = true
                        } else {
                            scope.launch { doHide(a.id, !curHidden) }
                        }
                    }
                    ViewerAction(Icons.Outlined.Delete, "删除") {
                        confirmDelete = currentAsset()?.id ?: return@ViewerAction
                    }
                }
            }
        }

        // 隐私空间解锁对话框（隐藏/解除隐藏前未解锁时弹出）
        if (showUnlock) {
            var unlockPwd by remember { mutableStateOf("") }
            var unlockErr by remember { mutableStateOf<String?>(null) }
            var unlocking by remember { mutableStateOf(false) }
            AlertDialog(
                onDismissRequest = { if (!unlocking) showUnlock = false },
                title = { Text("隐私空间") },
                text = {
                    Column {
                        Text("输入隐私密码以执行隐藏操作。")
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(
                            value = unlockPwd,
                            onValueChange = { unlockPwd = it; unlockErr = null },
                            placeholder = { Text("隐私密码") },
                            singleLine = true,
                            enabled = !unlocking,
                            visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                        )
                        unlockErr?.let {
                            Spacer(Modifier.height(6.dp))
                            Text(it, color = MaterialTheme.colorScheme.error,
                                style = MaterialTheme.typography.bodySmall)
                        }
                    }
                },
                confirmButton = {
                    TextButton(enabled = !unlocking && unlockPwd.isNotBlank(), onClick = {
                        unlocking = true; unlockErr = null
                        scope.launch {
                            try {
                                api.privacyUnlock(unlockPwd.trim())
                                showUnlock = false
                                pendingUnlockAction?.invoke()
                                pendingUnlockAction = null
                            } catch (e: Exception) {
                                unlockErr = e.message ?: "密码错误"
                            }
                            unlocking = false
                        }
                    }) { Text(if (unlocking) "验证中…" else "解锁") }
                },
                dismissButton = {
                    TextButton(enabled = !unlocking,
                        onClick = { showUnlock = false; pendingUnlockAction = null }) { Text("取消") }
                },
            )
        }

        // 删除索引确认对话框
        confirmDelete?.let { targetId ->
            AlertDialog(
                onDismissRequest = { confirmDelete = null },
                title = { Text("删除索引？") },
                text = { Text("将从 PC 端图库索引中移除这张照片（移入回收站）。\nPC 磁盘上的原文件不会被删除，可在 PC 端回收站恢复。") },
                confirmButton = {
                    TextButton(onClick = {
                        confirmDelete = null
                        scope.launch {
                            try {
                                api.deleteIndex(targetId)
                                pending = "已从图库索引移除"
                                onDeleted?.invoke()
                            } catch (e: Exception) {
                                pending = "删除失败：${e.message ?: "网络错误"}"
                            }
                        }
                    }) { Text("删除") }
                },
                dismissButton = {
                    TextButton(onClick = { confirmDelete = null }) { Text("取消") }
                },
            )
        }

        // ❤️ 加入相册对话框（收藏=内置相册固定第一项，点相册名即加入/移除）
        if (showAlbumPicker) {
            AlertDialog(
                onDismissRequest = { showAlbumPicker = false },
                title = { Text("❤️ 加入相册") },
                text = {
                    val list = albumPickList
                    when {
                        list == null -> Text("加载中…")
                        list.isEmpty() -> Text("还没有相册，请先在 PC 端新建")
                        else -> Column(
                            Modifier.verticalScroll(rememberScrollState())
                        ) {
                            list.forEach { album ->
                                val isFav = album.id == PhotoVaultApi.FAV_ALBUM_ID
                                val inAlbum = album.id in albumMemberIds
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clip(RoundedCornerShape(10.dp))
                                        .clickable { toggleAlbumPick(album.id) }
                                        .padding(vertical = 10.dp, horizontal = 4.dp),
                                ) {
                                    Text(if (inAlbum) "✅" else "⚪",
                                        fontSize = 16.sp, modifier = Modifier.width(30.dp))
                                    Text(
                                        (if (isFav) "❤️ " else "📁 ") + album.name +
                                            if (isFav) "（收藏）" else "",
                                        fontSize = 15.sp,
                                        modifier = Modifier.weight(1f),
                                    )
                                }
                            }
                            Spacer(Modifier.height(4.dp))
                            Text("点相册名即可加入或移除，收藏相册受 ❤ 控制",
                                fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showAlbumPicker = false }) { Text("完成") }
                },
            )
        }
    }
}

private fun formatDateTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "未知"
    // 形如 2026-11-29T21:47:33 → 2026-11-29 21:47
    return iso.replace("T", " ").take(16)
}

/**
 * 视频流式播放器：ExoPlayer + PlayerView，HTTP Range 边下边播（服务端 206）。
 * 设备令牌通过 DefaultHttpDataSource 请求头下发；playing=false 时自动暂停。
 */
@Composable
private fun VideoPlayer(api: PhotoVaultApi, assetId: String,
                        playing: Boolean, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val player = remember(assetId) {
        val dsFactory = DefaultHttpDataSource.Factory()
            .setDefaultRequestProperties(mapOf("X-Device-Token" to api.deviceToken))
            .setAllowCrossProtocolRedirects(true)
        ExoPlayer.Builder(ctx).build().apply {
            val source = ProgressiveMediaSource.Factory(dsFactory)
                .createMediaSource(MediaItem.fromUri(api.videoStreamUrl(assetId)))
            setMediaSource(source)
            prepare()
            playWhenReady = true
        }
    }
    // 翻到别的页/退出查看器：暂停并释放
    LaunchedEffect(playing, assetId) { player.playWhenReady = playing }
    DisposableEffect(assetId) { onDispose { player.release() } }
    AndroidView(
        factory = { vctx ->
            PlayerView(vctx).apply {
                useController = true          // 播放/暂停/进度条手势
                resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
                setShowSubtitleButton(false)
                setShowNextButton(false)
                setShowPreviousButton(false)
            }
        },
        update = { it.player = player },
        modifier = modifier,
    )
}

/** 详情面板单行：灰色标签 + 白色值。 */
@Composable
private fun DetailRow(label: String, value: String) {
    Row(Modifier.padding(vertical = 2.dp)) {
        Text(label, color = Color(0xFF999999), fontSize = 12.sp, modifier = Modifier.width(52.dp))
        Text(value, color = Color.White, fontSize = 12.sp, modifier = Modifier.weight(1f))
    }
}

/** 底部操作项：24dp 线框图标 + 11sp 标签（对齐相册类 App 通用样式）。 */
@Composable
private fun ViewerAction(icon: ImageVector, label: String, onClick: () -> Unit) {
    Column(horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.clip(RoundedCornerShape(12.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 18.dp, vertical = 4.dp)) {
        Icon(icon, contentDescription = label, tint = Color.White,
            modifier = Modifier.size(24.dp))
        Spacer(Modifier.height(4.dp))
        Text(label, color = Color.White.copy(alpha = 0.9f), fontSize = 11.sp)
    }
}

private fun JSONObject.str(k: String): String? =
    if (has(k) && !isNull(k)) optString(k).takeIf { it.isNotBlank() && it != "null" } else null

private fun JSONObject.num(k: String): Double? =
    if (has(k) && !isNull(k)) optDouble(k).takeIf { !it.isNaN() } else null

private fun formatSize(bytes: Long): String = when {
    bytes >= 1 shl 20 -> "%.1f MB".format(bytes / 1048576.0)
    bytes >= 1 shl 10 -> "%.0f KB".format(bytes / 1024.0)
    else -> "$bytes B"
}

private fun formatExposure(sec: Double): String = when {
    sec >= 1 -> "%.1f".format(sec).removeSuffix(".0") + " s"
    else -> "1/${(1 / sec).roundToInt()} s"
}

private fun formatDuration(sec: Double): String {
    val s = sec.roundToInt()
    return "${s / 60}:${(s % 60).toString().padStart(2, '0')}"
}
