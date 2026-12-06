package com.photovault.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Movie
import androidx.compose.material.icons.filled.PhotoLibrary
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.outlined.Movie
import androidx.compose.material.icons.outlined.PhotoLibrary
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import coil.ImageLoader
import coil.compose.LocalImageLoader
import com.photovault.app.data.PhotoVaultApi
import com.photovault.app.ui.BrowseScreen
import com.photovault.app.ui.GalleryScreen
import com.photovault.app.ui.HomeScreen
import com.photovault.app.ui.PairScreen
import com.photovault.app.ui.PhotoViewer
import com.photovault.app.ui.VideoScreen
import okhttp3.OkHttpClient

// ---------- 主题：深浅双主题（近黑底/暖白底 + 香槟金点缀） ----------

private val InkBg = Color(0xFF141210)        // 深色页面背景
private val InkSurface = Color(0xFF1C1915)   // 深色卡片/导航栏
private val InkBar = Color(0xFF181512)       // 深色底栏
private val Champagne = Color(0xFFD8B77C)    // 深色主题点缀：香槟金
private val Mist = Color(0xFFA89D8C)         // 深色次级文字

private val PaperBg = Color(0xFFFBF5EA)      // 浅色页面背景：暖白
private val PaperBar = Color(0xFFFFFDF9)     // 浅色底栏
private val Bronze = Color(0xFFA98042)       // 浅色主题点缀：深香槟金（浅底可读）

private val AppColorsDark = darkColorScheme(
    primary = Champagne,
    onPrimary = Color(0xFF201A0F),
    secondary = Color(0xFFB5A48A),
    background = InkBg,
    onBackground = Color(0xFFEAE4D9),
    surface = InkSurface,
    onSurface = Color(0xFFEAE4D9),
    surfaceVariant = Color(0xFF262119),
    onSurfaceVariant = Mist,
    outlineVariant = Color(0xFF352F26),
    error = Color(0xFFE57373),
)

private val AppColorsLight = lightColorScheme(
    primary = Bronze,
    onPrimary = Color(0xFFFFFDF9),
    secondary = Color(0xFF8A7A64),
    background = PaperBg,
    onBackground = Color(0xFF2E271D),
    surface = Color(0xFFFFFDF9),
    onSurface = Color(0xFF2E271D),
    surfaceVariant = Color(0xFFF2EADA),
    onSurfaceVariant = Color(0xFF8C7E6D),
    outlineVariant = Color(0xFFE7DCC6),
    error = Color(0xFFC62828),
)

private val AppTypography = Typography(
    titleLarge = TextStyle(fontSize = 22.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.2.sp),
    titleMedium = TextStyle(fontSize = 17.sp, fontWeight = FontWeight.SemiBold),
    titleSmall = TextStyle(fontSize = 15.sp, fontWeight = FontWeight.Medium),
    bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 24.sp),
    bodyMedium = TextStyle(fontSize = 14.sp, lineHeight = 20.sp),
    bodySmall = TextStyle(fontSize = 12.sp, lineHeight = 16.sp),
    labelLarge = TextStyle(fontSize = 14.sp, fontWeight = FontWeight.Medium),
    labelMedium = TextStyle(fontSize = 12.sp, fontWeight = FontWeight.Medium),
)

/**
 * 拾光集 Lumo 主界面。
 *
 * 导航：
 * - 未配对 → PairScreen（扫码/输配对码）
 * - 已配对 → 底部导航：图库（快速浏览）/ 筛选（时间线/人物/地点/相册）/ 视频 / 设置
 * - 点开照片 → 全屏 PhotoViewer（收藏/下载/删除索引），覆盖层方式打开，网格状态保留
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // 图片加载：对服务端请求自动附加设备令牌
        val imageLoader = ImageLoader.Builder(this)
            .okHttpClient {
                OkHttpClient.Builder()
                    .addInterceptor { chain ->
                        val req = chain.request()
                        val host = SettingsStore.host(this)
                        val base = if (host.startsWith("http")) host.trimEnd('/')
                        else "http://$host"
                        if (host.isNotEmpty() && req.url.toString().startsWith(base)) {
                            val token = SettingsStore.token(this)
                            val rb = req.newBuilder()
                            if (token.isNotEmpty()) rb.header("X-Device-Token", token)
                            chain.proceed(rb.build())
                        } else chain.proceed(req)
                    }
                    .connectTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
                    .readTimeout(30, java.util.concurrent.TimeUnit.SECONDS)
                    .build()
            }
            .build()

        setContent {
            // 主题偏好实时流：设置页切换立即生效（dark/light/system，默认深色）
            val themePref by com.photovault.app.SettingsStore
                .themeFlow(this).collectAsState(initial = "dark")
            val darkTheme = when (themePref) {
                "light" -> false
                "system" -> androidx.compose.foundation.isSystemInDarkTheme()
                else -> true
            }
            MaterialTheme(
                colorScheme = if (darkTheme) AppColorsDark else AppColorsLight,
                typography = AppTypography,
            ) {
                var paired by remember { mutableStateOf(SettingsStore.isPaired(this)) }
                Surface(Modifier.fillMaxSize()) {
                    if (!paired) {
                        PairScreen(onPaired = {
                            SettingsStore.markPaired(this)
                            paired = true
                        })
                    } else {
                        // 已配对 → 按用户开关恢复周期备份（App 冷启动自愈，不依赖设置页手动开）
                        androidx.compose.runtime.LaunchedEffect(Unit) {
                            com.photovault.app.backup.BackupScheduler.ensureScheduled(this@MainActivity)
                        }
                        CompositionLocalProvider(LocalImageLoader provides imageLoader) {
                            MainTabs(onUnpair = { paired = false }, darkTheme = darkTheme)
                        }
                    }
                }
            }
        }
    }
}

/** 底栏单项：矢量图标两态（未选线框 / 选中点缀色），深浅主题颜色随参。 */
@Composable
private fun RowScope.NavItem(current: Int, index: Int,
                    icon: ImageVector, iconSelected: ImageVector,
                    label: String, darkTheme: Boolean, onClick: () -> Unit) {
    val selected = current == index
    val accent = if (darkTheme) Champagne else Bronze
    NavigationBarItem(
        selected = selected,
        onClick = onClick,
        icon = { Icon(if (selected) iconSelected else icon, contentDescription = label) },
        label = { Text(label) },
        colors = NavigationBarItemDefaults.colors(
            selectedIconColor = accent,
            selectedTextColor = if (darkTheme) Color(0xFFEAE4D9) else Color(0xFF2E271D),
            unselectedIconColor = Color(0xFF8C7E6D),
            unselectedTextColor = Color(0xFF8C7E6D),
            indicatorColor = accent.copy(alpha = if (darkTheme) 0.14f else 0.12f),
        ),
    )
}

@Composable
private fun MainTabs(onUnpair: () -> Unit = {}, darkTheme: Boolean) {
    var tab by remember { mutableIntStateOf(0) }  // 0 图库 / 1 筛选 / 2 视频 / 3 设置
    var viewer by remember {
        mutableStateOf<Pair<List<PhotoVaultApi.LibraryAsset>, Int>?>(null)
    }
    // 删除索引等操作后 +1，让各页重新拉取
    var refreshKey by remember { mutableIntStateOf(0) }

    val context = androidx.compose.ui.platform.LocalContext.current
    val realApi = remember { PhotoVaultApi.fromSettings(context) }

    // 返回手势分层处理（最先组合 = 最低优先级，页面内部 BackHandler 会覆盖它）：
    // ① 查看器打开 → 关查看器（覆盖层处单独注册，优先级最高）
    // ② 不在图库 tab → 回图库
    // ③ 图库主界面 → 2 秒内连按两次才退出 App
    var lastBackAt by remember { mutableLongStateOf(0L) }
    BackHandler(enabled = viewer == null) {
        if (tab != 0) { tab = 0; return@BackHandler }
        val now = System.currentTimeMillis()
        if (now - lastBackAt < 2000) {
            (context as? android.app.Activity)?.finish()
        } else {
            lastBackAt = now
            android.widget.Toast.makeText(context, "再按一次返回键退出拾光集",
                android.widget.Toast.LENGTH_SHORT).show()
        }
    }

    Scaffold(
        containerColor = if (darkTheme) InkBg else PaperBg,
        bottomBar = {
        // 查看器打开时隐藏底栏（全屏沉浸）
        if (viewer == null) {
            NavigationBar(containerColor = if (darkTheme) InkBar else PaperBar) {
                NavItem(tab, 0, Icons.Outlined.PhotoLibrary, Icons.Filled.PhotoLibrary,
                    "图库", darkTheme, onClick = { tab = 0 })
                NavItem(tab, 1, Icons.Outlined.Tune, Icons.Outlined.Tune,
                    "筛选", darkTheme, onClick = { tab = 1 })
                NavItem(tab, 2, Icons.Outlined.Movie, Icons.Filled.Movie,
                    "视频", darkTheme, onClick = { tab = 2 })
                NavItem(tab, 3, Icons.Outlined.Settings, Icons.Filled.Settings,
                    "设置", darkTheme, onClick = { tab = 3 })
            }
        }
    }) { pad ->
        Box(Modifier.padding(pad)) {
            if (realApi == null) {
                Box(Modifier.fillMaxSize(), contentAlignment =
                androidx.compose.ui.Alignment.Center) {
                    Text("未配对，请先完成配对")
                }
                return@Box
            }
            // 各 tab 保持组合，切换/看图返回不丢状态（滚动位置、已加载分页）
            when (tab) {
                0 -> GalleryScreen(realApi, refreshKey = refreshKey) { assets, index ->
                    viewer = assets to index
                }
                1 -> BrowseScreen(realApi, refreshKey = refreshKey) { assets, index ->
                    viewer = assets to index
                }
                2 -> VideoScreen(realApi, refreshKey = refreshKey) { assets, index ->
                    viewer = assets to index
                }
                3 -> HomeScreen(onUnpair = onUnpair)
            }
            // 查看器为覆盖层：关闭后各页状态原样保留
            if (viewer != null) {
                // 最后组合 = 最高优先级：返回手势先关查看器而不是退出 App
                BackHandler { viewer = null }
                Box(Modifier.fillMaxSize().background(Color.Black)) {
                    PhotoViewer(
                        api = realApi,
                        assets = viewer!!.first,
                        initialIndex = viewer!!.second,
                        onDeleted = { refreshKey++; viewer = null },
                        onClose = { viewer = null },
                    )
                }
            }
        }
    }
}
