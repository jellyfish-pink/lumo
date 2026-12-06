package com.lumo.app.data

import android.content.Context
import com.lumo.app.SettingsStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okio.BufferedSink
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * PhotoVault 服务端 API 客户端（OkHttp，v1 直接用 org.json 免引 serde 库）。
 *
 * 对应服务端协议（见 server/lumo/routers/sync.py）：
 * - POST /api/pair/claim        配对码换令牌
 * - POST /api/sync/manifest     清单比对 → 返回需上传列表
 * - PUT  /api/sync/upload       单文件上传（multipart）
 */
class LumoApi(val baseUrl: String, val deviceToken: String) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    private fun jsonBody(o: JSONObject) = o.toString().toRequestBody("application/json".toMediaType())

    /** 配对结果。 */
    class PairResult(val ok: Boolean, val token: String? = null, val message: String? = null)

    /** 配对（IO 线程执行）。先探测服务可达性，再换令牌；错误信息可直接展示给用户。 */
    suspend fun pair(host: String, port: Int, code: String, deviceName: String): PairResult =
        withContext(Dispatchers.IO) {
            try {
                val probe = Request.Builder()
                    .url("http://$host:$port/api/system/health").get().build()
                client.newCall(probe).execute().use { resp ->
                    if (!resp.isSuccessful)
                        return@withContext PairResult(false, message = "服务端异常（HTTP ${resp.code}）")
                }
            } catch (e: Exception) {
                return@withContext PairResult(false, message =
                    "无法连接 $host:$port\n请确认：① 手机与电脑在同一 Wi-Fi\n② 电脑防火墙已放行 8765 端口\n③ 地址 IP 填写正确")
            }
            try {
                val body = JSONObject().put("code", code)
                    .put("device_name", deviceName).put("platform", "android")
                val req = Request.Builder().url("http://$host:$port/api/pair/claim")
                    .post(jsonBody(body)).build()
                client.newCall(req).execute().use { resp ->
                    val text = resp.body?.string() ?: ""
                    if (!resp.isSuccessful) {
                        val detail = runCatching { JSONObject(text).optString("detail") }
                            .getOrNull()?.takeIf { it.isNotBlank() }
                        PairResult(false, message = when {
                            resp.code == 400 || resp.code == 404 -> "配对码无效或已过期（配对码 10 分钟有效）"
                            detail != null -> detail
                            else -> "配对失败（HTTP ${resp.code}）"
                        })
                    } else {
                        val token = JSONObject(text).optString("token")
                        if (token.isNotEmpty()) PairResult(true, token = token)
                        else PairResult(false, message = "服务端未返回令牌")
                    }
                }
            } catch (e: Exception) {
                PairResult(false, message = "配对请求失败：${e.message ?: e.javaClass.simpleName}")
            }
        }

    class ManifestItem(val path: String, val name: String, val size: Long, val sha256: String)

    class ManifestResult(val upload: List<ManifestItem>, val known: List<String>,
                         val deleted: List<String> = emptyList())

    /** 清单比对：服务端返回哪些需要上传、哪些已存在。 */
    fun manifest(items: List<ManifestItem>): ManifestResult {
        val arr = JSONArray()
        for (it in items) {
            arr.put(JSONObject().put("path", it.path).put("name", it.name)
                .put("size", it.size).put("sha256", it.sha256))
        }
        val req = Request.Builder()
            .url("$baseUrl/api/sync/manifest")
            .header("X-Device-Token", deviceToken)
            .post(jsonBody(JSONObject().put("items", arr)))
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "manifest 失败: ${resp.code}" }
            val obj = JSONObject(resp.body!!.string())
            val upload = obj.getJSONArray("upload").let { ja ->
                (0 until ja.length()).map { i ->
                    val o = ja.getJSONObject(i)
                    ManifestItem(o.getString("path"), o.getString("name"), o.getLong("size"), o.getString("sha256"))
                }
            }
            val known = obj.getJSONArray("known").let { ja ->
                (0 until ja.length()).map { ja.getString(it) }
            }
            // v1.14：服务端墓碑命中的哈希（PC 上已删除，不再上传）
            val deleted = obj.optJSONArray("deleted")?.let { ja ->
                (0 until ja.length()).map { ja.getString(it) }
            } ?: emptyList()
            return ManifestResult(upload, known, deleted)
        }
    }

    /** 上传单个文件（multipart + 哈希头校验）。从 ContentResolver 流式直传，
     *  不再落临时文件（大视频省一倍时间和磁盘）。onProgress(bytesSent, total) 约每 1MB 回调。 */
    fun upload(ctx: Context, uri: android.net.Uri, name: String, size: Long, sha256: String,
               captureTimeSec: Long?, onProgress: ((Long, Long) -> Unit)? = null): String {
        val mime = if (name.substringAfterLast('.', "").lowercase()
                        in setOf("mp4", "mov", "m4v", "3gp", "mkv", "webm"))
            "video/mp4" else "image/jpeg"
        val filePart = object : RequestBody() {
            override fun contentType() = mime.toMediaType()
            override fun contentLength() = size
            override fun writeTo(sink: BufferedSink) {
                ctx.contentResolver.openInputStream(uri)?.use { input ->
                    val buf = ByteArray(256 shl 10)
                    var sent = 0L
                    var lastReport = 0L
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        sink.write(buf, 0, n)
                        sent += n
                        if (onProgress != null && sent - lastReport >= (1 shl 20)) {
                            lastReport = sent
                            onProgress(sent, size)
                        }
                    }
                } ?: throw java.io.IOException("无法打开文件流")
            }
        }
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("file", name, filePart)
            .build()
        val rb = Request.Builder()
            .url("$baseUrl/api/sync/upload")
            .header("X-Device-Token", deviceToken)
            .header("X-File-Name", name)
            .header("X-File-Hash", sha256)
            .header("X-File-Size", size.toString())
            .put(body)
        captureTimeSec?.let { rb.header("X-Capture-Time", it.toString()) }
        client.newCall(rb.build()).execute().use { resp ->
            check(resp.isSuccessful) { "上传失败: ${resp.code}" }
            return JSONObject(resp.body!!.string()).optString("status", "error")
        }
    }

    // ---------- PC 图库浏览（设备令牌只读访问 /api/library/*） ----------

    class LibraryAsset(
        val id: String,
        val mediaType: String,      // photo / video
        val name: String,
        val capturedAt: String?,    // ISO，可能为 null
        val favorite: Boolean,
        val durationS: Double?,
        val placeCity: String?,
        val hidden: Boolean = false,
    )

    class Page(val items: List<LibraryAsset>, val nextCursor: String?, val hasMore: Boolean)

    /** 时间线分页（支持搜索/收藏/媒体类型/城市/月份筛选）。IO 线程执行。 */
    suspend fun timeline(cursor: String? = null, q: String? = null, favorite: Boolean? = null,
                 mediaType: String? = null, city: String? = null,
                 month: String? = null, hidden: Boolean = false,
                 unlockToken: String? = null): Page = withContext(Dispatchers.IO) {
        val url = buildString {
            append("$baseUrl/api/library/timeline?")
            cursor?.let { append("cursor=${it.urlEncode()}&") }
            q?.takeIf { it.isNotBlank() }?.let { append("q=${it.urlEncode()}&") }
            favorite?.let { append("favorite=$it&") }
            mediaType?.let { append("media_type=$it&") }
            city?.let { append("city=${it.urlEncode()}&") }
            month?.let { append("month=${it.urlEncode()}&") }
            if (hidden) append("hidden=true&")
        }.trimEnd('?').trimEnd('&')
        if (hidden) fetchPageWithUnlock(url, unlockToken) else fetchPage(url)
    }

    class MonthAgg(val month: String, val count: Int)   // month 形如 "2004-12"

    /** AI 语义搜图（CLIP）：一句话描述画面 → 按相似度倒序的照片。IO 线程执行。 */
    suspend fun searchAi(q: String): List<LibraryAsset> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/search-ai?q=${q.urlEncode()}")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "AI 搜图失败: ${resp.code}" }
            val o = JSONObject(resp.body!!.string())
            val ja = o.getJSONArray("items")
            (0 until ja.length()).map { i -> parseAsset(ja.getJSONObject(i)) }
        }
    }

    /** 资产详情（EXIF/GPS/尺寸/大小等全量字段，原始 JSON）。IO 线程执行。 */
    suspend fun assetDetail(id: String): JSONObject = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$id")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "详情获取失败: ${resp.code}" }
            JSONObject(resp.body!!.string())
        }
    }

    /** 月份聚合列表（时间线选择用，按时间倒序）。 */
    suspend fun months(): List<MonthAgg> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/months")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "months 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            (0 until ja.length()).map { i ->
                val o = ja.getJSONObject(i)
                MonthAgg(o.getString("month"), o.getInt("count"))
            }
        }
    }

    /** 人物（AI 人脸聚类）。 */
    class Person(val id: String, val name: String, val count: Int,
                 val coverFaceId: String?)

    /** 人物列表（按照片数倒序）。 */
    suspend fun persons(): List<Person> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/persons")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "persons 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            (0 until ja.length()).map { i ->
                val o = ja.getJSONObject(i)
                Person(o.getString("id"), o.getString("name"), o.getInt("count"),
                    o.optString("cover_face_id", "").takeIf { it.isNotEmpty() })
            }
        }
    }

    /** 某人物的所有照片（一次性返回，非分页）。 */
    suspend fun personAssets(personId: String): List<LibraryAsset> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/persons/$personId/assets")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "person assets 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            (0 until ja.length()).map { parseAsset(ja.getJSONObject(it)) }
        }
    }

    class Place(val country: String?, val admin: String?, val city: String, val count: Int)

    /** 地点列表（国家→区划→城市三级展示）。旧版服务端可能按区划拆成多行，这里按（国家+城市）合并计数。 */
    suspend fun places(): List<Place> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/places")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "places 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            val merged = LinkedHashMap<String, Place>()
            for (i in 0 until ja.length()) {
                val o = ja.getJSONObject(i)
                val city = o.getString("city")
                // org.json 的 optString 遇 JSON null 会返回字符串 "null"，必须先 isNull 判断
                val country = if (o.isNull("country")) null
                              else o.optString("country", "").takeIf { it.isNotEmpty() }
                val admin = if (o.isNull("admin")) null
                            else o.optString("admin", "").takeIf { it.isNotEmpty() }
                val count = o.getInt("count")
                val key = "${country ?: ""}\u0001$city"
                val prev = merged[key]
                merged[key] = if (prev == null) Place(country, admin, city, count)
                              else Place(prev.country ?: country, prev.admin ?: admin,
                                         city, prev.count + count)
            }
            merged.values.sortedByDescending { it.count }
        }
    }

    /** 人脸裁切头像 URL（无需鉴权，与 PC 端一致）。 */
    fun faceUrl(faceId: String) = "$baseUrl/api/faces/$faceId/image"

    /** 收藏 / 取消收藏。 */
    suspend fun setFavorite(assetId: String, value: Boolean) = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$assetId/favorite")
            .header("X-Device-Token", deviceToken)
            .post(jsonBody(JSONObject().put("value", value)))
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "收藏失败: ${resp.code}" }
        }
    }

    /** 查询照片所属相册（收藏相册固定第一项）。 */
    suspend fun assetAlbums(assetId: String): List<Album> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$assetId/albums")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "assetAlbums 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            (0 until ja.length()).map { i ->
                val o = ja.getJSONObject(i)
                Album(o.getString("id"), o.getString("name"), 0, "",
                    o.optString("type", "manual"))
            }
        }
    }

    /** 加入相册（收藏相册 = 收藏）。 */
    suspend fun addToAlbum(albumId: String, assetId: String) = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/albums/$albumId/assets")
            .header("X-Device-Token", deviceToken)
            .post(jsonBody(JSONObject().put("asset_id", assetId)))
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "加入相册失败: ${resp.code}" }
        }
    }

    /** 从相册移除（收藏相册 = 取消收藏）。 */
    suspend fun removeFromAlbum(albumId: String, assetId: String) = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/albums/$albumId/assets/$assetId")
            .header("X-Device-Token", deviceToken)
            .delete()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "移出相册失败: ${resp.code}" }
        }
    }

    /** 删除索引：移入回收站（PC 磁盘文件不动）。 */
    suspend fun deleteIndex(assetId: String) = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$assetId")
            .header("X-Device-Token", deviceToken)
            .delete()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "删除索引失败: ${resp.code}" }
        }
    }

    /** 下载原图到本地文件（流式）。返回下载的字节数。 */
    suspend fun downloadFile(assetId: String, dest: File): Long = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$assetId/file?download=1")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "下载失败: ${resp.code}" }
            dest.outputStream().use { out ->
                resp.body!!.byteStream().copyTo(out)
            }
        }
    }

    /** 下载原图到任意输出流（MediaStore 保存用）。返回下载的字节数。 */
    suspend fun downloadTo(assetId: String, out: java.io.OutputStream): Long =
        withContext(Dispatchers.IO) {
            val req = Request.Builder()
                .url("$baseUrl/api/library/assets/$assetId/file?download=1")
                .header("X-Device-Token", deviceToken)
                .get()
                .build()
            client.newCall(req).execute().use { resp ->
                check(resp.isSuccessful) { "下载失败: ${resp.code}" }
                resp.body!!.byteStream().copyTo(out)
            }
        }

    /** 某相册内的资产分页。 */
    suspend fun albumAssets(albumId: String, cursor: String? = null): Page =
        withContext(Dispatchers.IO) {
            fetchPage(buildString {
                append("$baseUrl/api/library/albums/$albumId/assets")
                cursor?.let { append("?cursor=${it.urlEncode()}") }
            })
        }

    class Album(val id: String, val name: String, val count: Int, val coverId: String?,
                val type: String = "manual")

    /** 相册列表（第一项固定为内置「收藏」相册，type=favorites）。 */
    suspend fun albums(): List<Album> = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/library/albums")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "albums 失败: ${resp.code}" }
            val ja = JSONArray(resp.body!!.string())
            (0 until ja.length()).map { i ->
                val o = ja.getJSONObject(i)
                Album(o.getString("id"), o.getString("name"), o.getInt("count"),
                    o.optString("cover_id", ""), o.optString("type", "manual"))
            }
        }
    }

    private fun parseAsset(o: JSONObject) = LibraryAsset(
        id = o.getString("id"),
        mediaType = o.optString("media_type", "photo"),
        name = o.optString("name", ""),
        capturedAt = o.optString("captured_at", "").takeIf { it.isNotEmpty() },
        favorite = o.optBoolean("favorite", false),
        durationS = if (o.isNull("duration_s")) null else o.optDouble("duration_s"),
        placeCity = o.optString("place_city", "").takeIf { it.isNotEmpty() },
        hidden = o.optBoolean("hidden", false),
    )

    private fun fetchPage(url: String): Page {
        val req = Request.Builder()
            .url(url)
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "图库请求失败: ${resp.code}" }
            val obj = JSONObject(resp.body!!.string())
            val ja = obj.getJSONArray("items")
            val items = (0 until ja.length()).map { parseAsset(ja.getJSONObject(it)) }
            return Page(items,
                obj.optString("next_cursor", "").takeIf { it.isNotEmpty() },
                obj.optBoolean("has_more", false))
        }
    }

    private fun fetchPageWithUnlock(url: String, unlockToken: String?): Page {
        check(!unlockToken.isNullOrBlank()) { "隐私空间未解锁" }
        val req = Request.Builder()
            .url(url)
            .header("X-Device-Token", deviceToken)
            .header("X-Unlock-Token", unlockToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.code != 423) { "隐私空间已锁定，请重新输入密码" }
            check(resp.isSuccessful) { "图库请求失败: ${resp.code}" }
            val obj = JSONObject(resp.body!!.string())
            val ja = obj.getJSONArray("items")
            val items = (0 until ja.length()).map { parseAsset(ja.getJSONObject(it)) }
            return Page(items,
                obj.optString("next_cursor", "").takeIf { it.isNotEmpty() },
                obj.optBoolean("has_more", false))
        }
    }

    /** ---------- 隐私空间（隐藏照片的密码保护） ---------- */

    /** 隐私空间解锁会话（内存态，进程退出/服务端 30 分钟过期后需重新输入密码）。 */
    object PrivacySession {
        @Volatile var unlockToken: String? = null
        val unlocked: Boolean get() = !unlockToken.isNullOrBlank()
        fun reset() { unlockToken = null }
    }

    /** 隐私空间是否已设置密码（未设置时需先在电脑网页端设置）。 */
    suspend fun privacyProtected(): Boolean = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("$baseUrl/api/system/privacy-status")
            .header("X-Device-Token", deviceToken)
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.isSuccessful) { "查询隐私状态失败: ${resp.code}" }
            JSONObject(resp.body!!.string()).optBoolean("privacy_protected", false)
        }
    }

    /** 验证隐私密码，成功后把解锁令牌存进 PrivacySession（30 分钟有效）。 */
    suspend fun privacyUnlock(password: String): Unit = withContext(Dispatchers.IO) {
        val body = JSONObject().put("password", password).toString().toRequestBody(
            "application/json".toMediaType())
        val req = Request.Builder()
            .url("$baseUrl/api/system/privacy/unlock")
            .header("X-Device-Token", deviceToken)
            .post(body)
            .build()
        client.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) {
                val detail = runCatching { JSONObject(resp.body!!.string()).optString("detail") }
                    .getOrNull().takeIf { !it.isNullOrBlank() }
                throw Exception(detail ?: "密码错误")
            }
            val token = JSONObject(resp.body!!.string()).optString("token")
            check(token.isNotEmpty()) { "请先在电脑网页端设置隐私密码" }
            PrivacySession.unlockToken = token
        }
    }

    /** 隐藏/取消隐藏照片（需先 privacyUnlock 取得令牌）。 */
    suspend fun hideAsset(assetId: String, value: Boolean): Unit = withContext(Dispatchers.IO) {
        val token = PrivacySession.unlockToken
        check(!token.isNullOrBlank()) { "隐私空间未解锁" }
        val body = JSONObject().put("value", value).toString().toRequestBody(
            "application/json".toMediaType())
        val req = Request.Builder()
            .url("$baseUrl/api/library/assets/$assetId/hide")
            .header("X-Device-Token", deviceToken)
            .header("X-Unlock-Token", token)
            .post(body)
            .build()
        client.newCall(req).execute().use { resp ->
            check(resp.code != 423) { "隐私空间已锁定，请重新输入密码" }
            check(resp.isSuccessful) { "操作失败: ${resp.code}" }
        }
    }

    /** 缩略图 URL（size: small=网格 / large=查看）。 */
    fun thumbUrl(assetId: String, size: String = "small") =
        "$baseUrl/api/library/assets/$assetId/thumbnail?size=$size"

    /** 原图 URL。 */
    fun fileUrl(assetId: String) = "$baseUrl/api/library/assets/$assetId/file"

    /** 视频流地址（配合 ExoPlayer + X-Device-Token 头，服务端 Range/206 边下边播）。 */
    fun videoStreamUrl(assetId: String) = "$baseUrl/api/library/assets/$assetId/file"

    private fun String.urlEncode(): String =
        java.net.URLEncoder.encode(this, "UTF-8")

    companion object {
        /** 「收藏」内置相册的固定虚拟 id（与 PC 端一致）。 */
        const val FAV_ALBUM_ID = "__favorites__"

        fun fromSettings(ctx: Context): LumoApi? {
            val host = SettingsStore.host(ctx)
            val token = SettingsStore.token(ctx)
            if (host.isEmpty() || token.isEmpty()) return null
            // host 形如 "10.0.0.5" 或 "10.0.0.5:8765" 或带协议；无端口时补默认 8765
            val bare = host.removePrefix("http://").removePrefix("https://").trimEnd('/')
            val withPort = if (bare.contains(':')) bare else "$bare:8765"
            return LumoApi("http://$withPort", token)
        }
    }
}

/** 后台协程封装。 */
suspend fun <T> apiCall(block: () -> T): T = withContext(Dispatchers.IO) { block() }
