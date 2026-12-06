package com.photovault.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.FolderOpen
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import coil.compose.LocalImageLoader
import coil.request.ImageRequest
import com.photovault.app.data.PhotoVaultApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlin.math.max
import kotlin.math.roundToInt

/**
 * 图库页（第一个菜单）：全库快速浏览。
 * 按月分组 + 月份快速跳转 + 右侧拖动滚动条 + 常显当前月份角标 + 预加载 + 搜索。
 */
@Composable
fun GalleryScreen(api: PhotoVaultApi,
                  refreshKey: Int = 0,
                  onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    var searchQ by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    var aiMode by remember { mutableStateOf(false) }        // false=名称搜索 true=AI 语义搜图
    var aiQuery by remember { mutableStateOf("") }          // AI 搜索按回车提交，避免逐字请求

    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (searching) {
                OutlinedTextField(
                    value = searchQ,
                    onValueChange = { searchQ = it },
                    modifier = Modifier.weight(1f),
                    placeholder = { Text(if (aiMode) "描述画面内容，如：海边日落" else "搜名称/地点/相机") },
                    singleLine = true,
                    textStyle = MaterialTheme.typography.bodyMedium,
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                        imeAction = androidx.compose.ui.text.input.ImeAction.Search),
                    keyboardActions = androidx.compose.foundation.text.KeyboardActions(
                        onSearch = { aiQuery = searchQ.trim() }),
                )
                TextButton(onClick = { searching = false; searchQ = ""; aiQuery = "" }) { Text("取消") }
            } else {
                Text("图库", style = MaterialTheme.typography.titleLarge, modifier = Modifier.weight(1f))
                TextButton(onClick = { searching = true }) { Text("搜索") }
            }
        }
        if (searching) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.padding(horizontal = 16.dp)) {
                FilterChip(selected = !aiMode, onClick = { aiMode = false }, label = { Text("名称") })
                FilterChip(selected = aiMode, onClick = {
                    aiMode = true
                    if (aiQuery.isBlank()) aiQuery = searchQ.trim()
                }, label = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Outlined.AutoAwesome, contentDescription = null,
                            modifier = Modifier.size(16.dp))
                        Text(" AI 语义")
                    }
                })
            }
        }
        if (searching && aiMode) {
            AiSearchGrid(api, q = aiQuery, onOpenViewer = onOpenViewer)
        } else {
            AssetGrid(api, q = searchQ.takeIf { searching && it.isNotBlank() },
                favorite = null, onOpenViewer = onOpenViewer,
                refreshKey = refreshKey, monthChips = true)
        }
    }
}

/** AI 语义搜图结果（一次性列表，按相似度倒序；回车/搜索键提交）。 */
@Composable
private fun AiSearchGrid(api: PhotoVaultApi, q: String,
                 onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    var results by remember { mutableStateOf<List<PhotoVaultApi.LibraryAsset>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(q) {
        results = null; error = null
        if (q.isBlank()) return@LaunchedEffect
        try { results = api.searchAi(q) } catch (e: Exception) {
            android.util.Log.e("PVAiSearch", "search-ai failed", e); error = e.message
        }
    }
    when {
        q.isBlank() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("输入一句话描述想找的画面，按搜索键开始\n例如「海边 日落」「生日 蛋糕」「雪山」",
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center)
        }
        error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("搜索失败：$error", color = MaterialTheme.colorScheme.error)
        }
        results == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator()
        }
        results!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("没有语义匹配的照片，换个说法试试")
        }
        else -> Column(Modifier.fillMaxSize()) {
            Text("按画面内容匹配 · 相似度从高到低 · ${results!!.size} 张",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
            AssetGridList(api, results!!, onOpenViewer)
        }
    }
}

/**
 * 筛选页（第二个菜单）：时间线 / 人物 / 地点 / 相册 / 隐私 五个子标签。
 * 收藏已并入相册（相册列表第一项固定「❤️ 收藏」）；
 * 隐私子页是受密码保护的隐藏照片区（解锁后可查看/解除隐藏）。
 */
@Composable
fun BrowseScreen(api: PhotoVaultApi,
                 refreshKey: Int = 0,
                 onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    var sub by remember { mutableIntStateOf(0) }  // 0 时间线 / 1 人物 / 2 地点 / 3 相册 / 4 隐私
    // 返回手势：非时间线子页先退回时间线（主界面两次退出由外层处理）
    BackHandler(enabled = sub != 0) { sub = 0 }
    Column(Modifier.fillMaxSize()) {
        ScrollableTabRow(selectedTabIndex = sub, edgePadding = 8.dp) {
            Tab(sub == 0, onClick = { sub = 0 }) { TabLabel("时间线") }
            Tab(sub == 1, onClick = { sub = 1 }) { TabLabel("人物") }
            Tab(sub == 2, onClick = { sub = 2 }) { TabLabel("地点") }
            Tab(sub == 3, onClick = { sub = 3 }) { TabLabel("相册") }
            Tab(sub == 4, onClick = { sub = 4 }) { TabLabel("🔒 隐私") }
        }
        Box(Modifier.weight(1f)) {
            when (sub) {
                0 -> TimelineScreen(api, refreshKey, onOpenViewer)
                1 -> PersonsScreen(api, onOpenViewer)
                2 -> PlacesScreen(api, onOpenViewer)
                3 -> AlbumsScreen(api, refreshKey, onOpenViewer)
                4 -> PrivacyScreen(api, refreshKey, onOpenViewer)
            }
        }
    }
}

@Composable
private fun TabLabel(text: String) {
    Box(Modifier.padding(10.dp)) { Text(text) }
}

/**
 * 时间线（筛选子页）：类似地点页——先选年月，再看该月的照片。
 */
@Composable
fun TimelineScreen(api: PhotoVaultApi,
                   refreshKey: Int = 0,
                   onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    var selectedMonth by remember { mutableStateOf<String?>(null) }

    if (selectedMonth != null) {
        Column(Modifier.fillMaxSize()) {
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.padding(horizontal = 8.dp)) {
                TextButton(onClick = { selectedMonth = null }) { Text("← 返回") }
                Text(formatMonthHeader(selectedMonth!!), style = MaterialTheme.typography.titleMedium)
            }
            AssetGrid(api, q = null, favorite = null, onOpenViewer = onOpenViewer,
                refreshKey = refreshKey, month = selectedMonth)
        }
        return
    }

    var months by remember { mutableStateOf<List<PhotoVaultApi.MonthAgg>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(refreshKey) {
        try { months = api.months() } catch (e: Exception) {
            android.util.Log.e("PVTimeline", "months failed", e); error = e.message
        }
    }

    Column(Modifier.fillMaxSize()) {
        Text("时间线", style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        when {
            error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
            }
            months == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            months!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("还没有照片")
            }
            else -> {
                // 快速选择：顶部年份 chips + 12 个月紧凑格（一屏全见，无需滚动找）
                val years: List<String> = remember(months) {
                    months!!.map { it.month.take(4) }.distinct()
                }
                var selectedYear by remember(months) { mutableStateOf(years.first()) }
                val countByMonth = remember(months) { months!!.associate { it.month to it.count } }

                Column(Modifier.fillMaxSize()) {
                    LazyRow(
                        contentPadding = PaddingValues(horizontal = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                    ) {
                        items(years.size, key = { years[it] }) { i ->
                            val y = years[i]
                            FilterChip(
                                selected = y == selectedYear,
                                onClick = { selectedYear = y },
                                label = { Text("${y} 年") },
                            )
                        }
                    }
                    Row(modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp)) {
                        Text("选择月份查看照片", style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Column(
                        Modifier.fillMaxSize().padding(horizontal = 8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        (1..12).chunked(4).forEach { rowMonths ->
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                rowMonths.forEach { m ->
                                    val key = "%s-%02d".format(selectedYear, m)
                                    val c = countByMonth[key] ?: 0
                                    Surface(
                                        onClick = { selectedMonth = key },
                                        enabled = c > 0,
                                        shape = RoundedCornerShape(10.dp),
                                        color = if (c > 0) MaterialTheme.colorScheme.surfaceVariant
                                                else MaterialTheme.colorScheme.surface,
                                        modifier = Modifier.weight(1f),
                                    ) {
                                        Column(
                                            Modifier.fillMaxWidth().padding(vertical = 14.dp),
                                            horizontalAlignment = Alignment.CenterHorizontally,
                                        ) {
                                            Text("${m} 月", style = MaterialTheme.typography.titleSmall)
                                            Text(
                                                if (c > 0) "$c 张" else "—",
                                                style = MaterialTheme.typography.bodySmall,
                                                color = if (c > 0) MaterialTheme.colorScheme.onSurfaceVariant
                                                        else MaterialTheme.colorScheme.outlineVariant,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/** 相册（筛选子页）：列表第一项固定「❤️ 收藏」（服务端内置相册）。 */
@Composable
fun AlbumsScreen(api: PhotoVaultApi,
                 refreshKey: Int = 0,
                 onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    var openAlbum by remember { mutableStateOf<Pair<String, String>?>(null) }

    // 返回手势：相册详情先退回相册列表
    BackHandler(enabled = openAlbum != null) { openAlbum = null }
    if (openAlbum != null) {
        Column(Modifier.fillMaxSize()) {
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.padding(horizontal = 8.dp)) {
                TextButton(onClick = { openAlbum = null }) { Text("← 返回") }
                Text(openAlbum!!.second, style = MaterialTheme.typography.titleMedium)
            }
            AlbumAssetsGrid(api, openAlbum!!.first, refreshKey, onOpenViewer)
        }
        return
    }

    Column(Modifier.fillMaxSize()) {
        Text("相册", style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        AlbumsView(api) { id, name -> openAlbum = id to name }
    }
}

/** 视频页（独立菜单）：全库视频 + 月份快速跳转 + 拖动滚动条 + 预加载。 */
@Composable
fun VideoScreen(api: PhotoVaultApi,
                refreshKey: Int = 0,
                onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    Column(Modifier.fillMaxSize()) {
        Text("视频", style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        AssetGrid(api, q = null, favorite = null, onOpenViewer = onOpenViewer,
            refreshKey = refreshKey, monthChips = true, mediaType = "video")
    }
}

/** 滚动快照键：筛选参数变化时重置加载。 */
private data class GridFilter(
    val q: String?, val favorite: Boolean?, val city: String?,
    val mediaType: String?, val month: String?,
)

/**
 * 通用滚动网格：按月分组 + 游标无限滚动 + 预加载 + 拖动滚动条 + 常显月份角标。
 * city / mediaType / month 非空时分别为地点 / 类型 / 月份筛选。
 */
@Composable
fun AssetGrid(api: PhotoVaultApi, q: String?, favorite: Boolean?,
              onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit,
              city: String? = null, refreshKey: Int = 0, monthChips: Boolean = false,
              mediaType: String? = null, month: String? = null,
              hidden: Boolean = false, unlockToken: String? = null) {
    val gridState = rememberLazyGridState()
    val scope = rememberCoroutineScope()

    var assets by remember { mutableStateOf<List<PhotoVaultApi.LibraryAsset>>(emptyList()) }
    var cursor by remember { mutableStateOf<String?>(null) }
    var hasMore by remember { mutableStateOf(true) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    val filter = remember(q, favorite, city, mediaType, month) {
        GridFilter(q, favorite, city, mediaType, month)
    }

    // 首次加载 / 筛选变化时重置
    LaunchedEffect(filter, refreshKey) {
        loading = true; error = null
        try {
            val page = api.timeline(cursor = null, q = filter.q, favorite = filter.favorite,
                city = filter.city, mediaType = filter.mediaType, month = filter.month,
                hidden = hidden, unlockToken = unlockToken)
            assets = page.items; cursor = page.nextCursor; hasMore = page.hasMore
        } catch (e: Exception) {
            android.util.Log.e("PVGallery", "timeline failed", e)
            error = e.message ?: "加载失败"
        }
        loading = false
    }

    // 滚动接近底部 → 加载下一页。
    // 必须用单个常驻 effect + snapshotFlow：不能用 keyed(nearBottom) 的 LaunchedEffect——
    // 请求发出后 loading 翻转会立刻重启该 effect 并取消自身，正在进行的分页数据被整体丢弃，
    // 表现为网格只加载出前两页（约 120 张）就再也不继续。
    LaunchedEffect(filter, refreshKey) {
        snapshotFlow {
            val last = gridState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
            Triple(last, assets.size, hasMore)
        }.collect { (last, size, more) ->
            if (!more || size == 0 || loading || last < size - 12) return@collect
            loading = true
            try {
                val next = cursor?.let {
                    api.timeline(cursor = it, q = filter.q, favorite = filter.favorite,
                        city = filter.city, mediaType = filter.mediaType, month = filter.month,
                        hidden = hidden, unlockToken = unlockToken)
                }
                if (next != null) {
                    assets = assets + next.items
                    cursor = next.nextCursor
                    hasMore = next.hasMore
                } else hasMore = false
            } catch (e: Exception) {
                android.util.Log.e("PVGallery", "load more failed", e)
            }
            loading = false
        }
    }

    // 扁平化：月份表头 + 照片交错
    val entries = remember(assets) {
        buildList<GridEntry> {
            var lastMonth = ""
            assets.forEach { a ->
                val m = a.capturedAt?.take(7) ?: ""
                if (m.isNotEmpty() && m != lastMonth) {
                    add(GridEntry.Header(m)); lastMonth = m
                }
                add(GridEntry.Photo(a))
            }
        }
    }
    // 月份 -> 网格条目索引（供月份跳转）
    val monthEntries: List<Pair<String, Int>> = remember(entries) {
        buildList {
            entries.forEachIndexed { i, e ->
                if (e is GridEntry.Header) add(e.month to i)
            }
        }
    }

    // 当前月份角标：由网格位置直接推导（不依赖滚动事件，打开查看器返回后立即正确）
    val currentMonth by remember(monthEntries) {
        derivedStateOf {
            val idx = gridState.firstVisibleItemIndex
            var m = ""
            for (p in monthEntries) { if (p.second <= idx) m = p.first else break }
            m
        }
    }

    // 预加载：对即将进入屏幕的缩略图提前发起请求（快滚/快跳不白屏）
    val imageLoader = LocalImageLoader.current
    val ctx = LocalContext.current
    val prefetched = remember { mutableSetOf<String>() }
    LaunchedEffect(entries) {
        snapshotFlow { gridState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: -1 }
            .collect { last ->
                if (last < 0) return@collect
                // 提前请求更远处的缩略图，跟上快滚条拖动速度
                val until = minOf(entries.size, last + 48)
                for (i in last + 1 until until) {
                    val e = entries[i]
                    if (e is GridEntry.Photo && prefetched.add(e.asset.id)) {
                        imageLoader.enqueue(
                            ImageRequest.Builder(ctx)
                                .data(api.thumbUrl(e.asset.id, "small"))
                                .size(256)
                                .build()
                        )
                    }
                }
            }
    }

    when {
        error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
        }
        assets.isEmpty() && !loading ->
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(if (favorite == true) "还没有收藏的照片"
                     else if (mediaType == "video") "PC 端还没有视频"
                     else if (!city.isNullOrEmpty()) "该地点还没有照片"
                     else if (!month.isNullOrEmpty()) "该月份还没有照片"
                     else "PC 端还没有照片")
            }
        else -> Column(Modifier.fillMaxSize()) {
            // 月份快速跳转 chips
            if (monthChips && monthEntries.size > 1) {
                LazyRow(
                    contentPadding = PaddingValues(horizontal = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                ) {
                    items(monthEntries.size, key = { monthEntries[it].first }) { i ->
                        val m = monthEntries[i].first
                        val idx = monthEntries[i].second
                        FilterChip(
                            selected = false,
                            onClick = { scope.launch { gridState.scrollToItem(idx) } },
                            label = { Text(formatMonthHeader(m)) },
                        )
                    }
                }
            }
            Box(Modifier.weight(1f)) {
                LazyVerticalGrid(
                    columns = GridCells.Fixed(4),
                    state = gridState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(2.dp),
                    horizontalArrangement = Arrangement.spacedBy(2.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    itemsIndexed(
                        entries,
                        span = { _, e -> if (e is GridEntry.Header) GridItemSpan(maxLineSpan) else GridItemSpan(1) },
                        key = { _, e ->
                            when (e) {
                                is GridEntry.Header -> "h_${e.month}"
                                is GridEntry.Photo -> "p_${e.asset.id}"
                            }
                        },
                    ) { _, e ->
                        when (e) {
                            is GridEntry.Header -> Text(
                                formatMonthHeader(e.month),
                                style = MaterialTheme.typography.titleSmall,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .background(MaterialTheme.colorScheme.surface)
                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                            )
                            is GridEntry.Photo -> {
                                val idx = assets.indexOfFirst { it.id == e.asset.id }
                                GridTile(api, e.asset) {
                                    onOpenViewer(assets, if (idx >= 0) idx else 0)
                                }
                            }
                        }
                    }
                    if (loading) {
                        item(span = { GridItemSpan(maxLineSpan) }, key = "loading") {
                            Box(Modifier.fillMaxWidth().padding(16.dp),
                                contentAlignment = Alignment.Center) {
                                CircularProgressIndicator(Modifier.size(24.dp))
                            }
                        }
                    }
                    if (!hasMore && assets.isNotEmpty()) {
                        item(span = { GridItemSpan(maxLineSpan) }, key = "end") {
                            Box(Modifier.fillMaxWidth().padding(12.dp),
                                contentAlignment = Alignment.Center) {
                                Text("共 ${assets.size} 张", fontSize = 12.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
                FastScrollbar(gridState, entries.size, Modifier.align(Alignment.CenterEnd))
                // 当前月份常显角标（图库/视频/收藏网格）
                if (monthChips && currentMonth.isNotEmpty()) {
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        tonalElevation = 4.dp,
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(top = 6.dp, end = 18.dp),
                    ) {
                        Text(
                            formatMonthHeader(currentMonth),
                            style = MaterialTheme.typography.labelLarge,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                        )
                    }
                }
            }
        }
    }
}

/**
 * 右侧拖动快速滚动条：按住拖动直接跳到对应位置（类似相册 App 的快滚条）。
 * 条目少于 30 个时不显示。
 */
@Composable
private fun FastScrollbar(gridState: androidx.compose.foundation.lazy.grid.LazyGridState,
                          itemCount: Int, modifier: Modifier = Modifier) {
    if (itemCount < 30) return
    var dragging by remember { mutableStateOf(false) }
    var dragY by remember { mutableFloatStateOf(0f) }
    var job by remember { mutableStateOf<Job?>(null) }
    val scope = rememberCoroutineScope()
    val density = LocalDensity.current

    BoxWithConstraints(modifier.fillMaxSize()) {
        val trackPx = constraints.maxHeight.toFloat()
        if (trackPx <= 0f) return@BoxWithConstraints
        val visibleCount = gridState.layoutInfo.visibleItemsInfo.size
            .coerceAtLeast(1).coerceAtMost(itemCount)
        val thumbHpx = max(with(density) { 48.dp.toPx() },
            trackPx * (visibleCount.toFloat() / itemCount)).coerceAtMost(trackPx)
        val trackAvail = (trackPx - thumbHpx).coerceAtLeast(1f)
        val computedY = if (itemCount > visibleCount)
            (gridState.firstVisibleItemIndex.toFloat() / (itemCount - visibleCount)) * trackAvail
        else 0f
        val thumbY = (if (dragging) dragY else computedY).coerceIn(0f, trackAvail)

        Box(
            Modifier
                .align(Alignment.TopEnd)
                .padding(end = 2.dp)
                .offset { IntOffset(0, thumbY.roundToInt()) }
                .size(width = 8.dp, height = with(density) { thumbHpx.toDp() })
                .background(Color(0x8A212121), RoundedCornerShape(4.dp))
                .pointerInput(itemCount) {
                    detectDragGestures(
                        onDragStart = { dragging = true; dragY = computedY },
                        onDrag = { ch, amt ->
                            ch.consume()
                            dragY = (dragY + amt.y).coerceIn(0f, trackAvail)
                            val target = ((dragY / trackAvail) * (itemCount - 1)).toInt()
                                .coerceIn(0, itemCount - 1)
                            job?.cancel()
                            job = scope.launch { gridState.scrollToItem(target) }
                        },
                        onDragEnd = { dragging = false },
                        onDragCancel = { dragging = false },
                    )
                },
        )
    }
}

private fun formatMonthHeader(ym: String): String {
    if (ym.length != 7) return "未知时间"
    val parts = ym.split("-")
    return "${parts[0]} 年 ${parts[1].toInt()} 月"
}

/** 网格条目：月份表头或照片。 */
private sealed interface GridEntry {
    data class Header(val month: String) : GridEntry
    data class Photo(val asset: PhotoVaultApi.LibraryAsset) : GridEntry
}

/** 单个网格块：缩略图 + 视频角标 + 收藏角标。 */
@Composable
private fun GridTile(api: PhotoVaultApi, asset: PhotoVaultApi.LibraryAsset,
                     onClick: () -> Unit) {
    Box(
        Modifier
            .aspectRatio(1f)
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .clickable(onClick = onClick),
    ) {
        AsyncImage(
            model = ImageRequest.Builder(LocalContext.current)
                .data(api.thumbUrl(asset.id, "small")).crossfade(true).build(),
            contentDescription = asset.name,
            contentScale = ContentScale.Crop,
            modifier = Modifier.fillMaxSize(),
        )
        // 视频：居中播放三角（不论有无时长都显示，便于和照片区分）
        if (asset.mediaType == "video") {
            Box(
                Modifier
                    .align(Alignment.Center)
                    .size(34.dp)
                    .background(Color(0x66000000), RoundedCornerShape(50)),
                contentAlignment = Alignment.Center,
            ) { Icon(Icons.Filled.PlayArrow, contentDescription = "播放视频",
                tint = Color.White, modifier = Modifier.size(18.dp)) }
        }
        // 视频时长角标（解析成功才显示）
        if (asset.mediaType == "video") {
            asset.durationS?.let {
                Text(
                    formatDuration(it),
                    color = Color.White,
                    fontSize = 10.sp,
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(4.dp)
                        .background(Color(0x88000000), RoundedCornerShape(4.dp))
                        .padding(horizontal = 4.dp, vertical = 1.dp),
                )
            }
        }
        if (asset.favorite) {
            Text("♥", color = Color(0xFFE4756B), fontSize = 12.sp,
                modifier = Modifier.align(Alignment.TopEnd).padding(4.dp))
        }
    }
}

private fun formatDuration(sec: Double): String {
    val s = sec.toLong()
    return "%d:%02d".format(s / 60, s % 60)
}

// ---------- 相册 ----------

@Composable
private fun AlbumsView(api: PhotoVaultApi, onOpen: (String, String) -> Unit) {
    var albums by remember { mutableStateOf<List<PhotoVaultApi.Album>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        try { albums = api.albums() } catch (e: Exception) {
            android.util.Log.e("PVGallery", "albums failed", e); error = e.message
        }
    }
    when {
        error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
        }
        albums == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator()
        }
        albums!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("PC 端还没有相册")
        }
        else -> Column(Modifier.padding(vertical = 8.dp)) {
            albums!!.forEach { a ->
                val isFav = a.type == "favorites"
                ListItem(
                    headlineContent = { Text(if (isFav) "❤️ ${a.name}" else a.name) },
                    supportingContent = { Text("${a.count} 张") },
                    leadingContent = {
                        if (!a.coverId.isNullOrEmpty()) {
                            AsyncImage(
                                model = api.thumbUrl(a.coverId, "small"),
                                contentDescription = null,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.size(48.dp),
                            )
                        } else {
                            Surface(shape = RoundedCornerShape(8.dp),
                                color = MaterialTheme.colorScheme.surfaceVariant) {
                                Box(Modifier.size(48.dp), contentAlignment = Alignment.Center) {
                                    Icon(
                                        if (isFav) Icons.Filled.Favorite
                                        else Icons.Outlined.FolderOpen,
                                        contentDescription = null,
                                        tint = if (isFav) Color(0xFFE4756B)
                                        else MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.size(22.dp),
                                    )
                                }
                            }
                        }
                    },
                    modifier = Modifier.clickable(onClick = { onOpen(a.id, a.name) }),
                )
            }
        }
    }
}

/** 相册内容网格。 */
@Composable
private fun AlbumAssetsGrid(api: PhotoVaultApi, albumId: String, refreshKey: Int = 0,
                            onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    var assets by remember(albumId) { mutableStateOf<List<PhotoVaultApi.LibraryAsset>>(emptyList()) }
    var cursor by remember(albumId) { mutableStateOf<String?>(null) }
    var hasMore by remember(albumId) { mutableStateOf(true) }
    var loading by remember(albumId) { mutableStateOf(false) }
    var error by remember(albumId) { mutableStateOf<String?>(null) }

    LaunchedEffect(albumId, refreshKey) {
        loading = true
        try {
            val page = api.albumAssets(albumId)
            assets = page.items; cursor = page.nextCursor; hasMore = page.hasMore
        } catch (e: Exception) {
            android.util.Log.e("PVGallery", "album assets failed", e); error = e.message
        }
        loading = false
    }

    when {
        error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
        }
        assets.isEmpty() && !loading ->
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { Text("相册为空") }
        else -> AssetGridList(api, assets, onOpenViewer)
    }
}

/** 通用静态网格（相册/人物/地点筛选结果共用）。 */
@Composable
fun AssetGridList(api: PhotoVaultApi,
                  assets: List<PhotoVaultApi.LibraryAsset>,
                  onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    LazyVerticalGrid(
        columns = GridCells.Fixed(4),
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(2.dp),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        itemsIndexed(assets, key = { _, a -> a.id }) { i, asset ->
            GridTile(api, asset) { onOpenViewer(assets, i) }
        }
    }
}
