package com.lumo.app.data

import android.content.Context
import android.content.Intent
import android.content.ContentValues
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.core.content.FileProvider
import java.io.File

/**
 * 把 PC 端原图/视频下载保存到手机相册；以及导出到缓存供其他应用打开。
 * Android 10+ 走 MediaStore（无需存储权限），旧版本写公共目录。
 */
object Downloader {

    /** 下载并保存。返回结果消息（给 UI 提示用）。 */
    suspend fun saveToGallery(ctx: Context, api: LumoApi,
                              assetId: String, fileName: String, isVideo: Boolean): String {
        val mime = if (isVideo) "video/mp4" else "image/jpeg"
        return if (Build.VERSION.SDK_INT >= 29) {
            val collection = if (isVideo)
                MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            else
                MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            val relPath = if (isVideo) "Movies/Lumo" else "Pictures/Lumo"
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, uniqueName(ctx, collection, relPath, fileName))
                put(MediaStore.MediaColumns.MIME_TYPE, mime)
                put(MediaStore.MediaColumns.RELATIVE_PATH, relPath)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val resolver = ctx.contentResolver
            val uri = resolver.insert(collection, values)
                ?: return "保存失败：无法创建相册文件"
            try {
                val size = resolver.openOutputStream(uri)?.use { out ->
                    api.downloadTo(assetId, out)
                } ?: return "保存失败：无法写入文件"
                values.clear()
                values.put(MediaStore.MediaColumns.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
                return "已保存到相册 $relPath（${size / 1024} KB）"
            } catch (e: Exception) {
                resolver.delete(uri, null, null)
                return "下载失败：${e.message ?: "网络错误"}"
            }
        } else {
            // Android 9 及以下：写公共目录（需 WRITE_EXTERNAL_STORAGE，Manifest 已声明 maxSdkVersion=28）
            val dir = File(Environment.getExternalStoragePublicDirectory(
                if (isVideo) Environment.DIRECTORY_MOVIES else Environment.DIRECTORY_PICTURES,
            ), "Lumo").apply { mkdirs() }
            val dest = File(dir, uniqueLegacyName(dir, fileName))
            return try {
                val size = api.downloadFile(assetId, dest)
                "已保存到 ${dest.absolutePath}（${size / 1024} KB）"
            } catch (e: Exception) {
                dest.delete()
                "下载失败：${e.message ?: "网络错误"}"
            }
        }
    }

    /** MediaStore 里同名文件自动加序号后缀。 */
    private fun uniqueName(ctx: Context, collection: android.net.Uri,
                           relPath: String, fileName: String): String {
        val resolver = ctx.contentResolver
        val dot = fileName.lastIndexOf('.')
        val base = if (dot > 0) fileName.substring(0, dot) else fileName
        val ext = if (dot > 0) fileName.substring(dot) else ""
        var name = fileName
        for (i in 1..99) {
            val proj = arrayOf(MediaStore.MediaColumns._ID)
            val sel = "${MediaStore.MediaColumns.RELATIVE_PATH}=? AND ${MediaStore.MediaColumns.DISPLAY_NAME}=?"
            resolver.query(collection, proj, sel, arrayOf("$relPath/", name), null)?.use { c ->
                if (c.count == 0) return name
            } ?: return name
            name = "$base(${i})$ext"
        }
        return "$base$ext"
    }

    private fun uniqueLegacyName(dir: File, fileName: String): String {
        val dot = fileName.lastIndexOf('.')
        val base = if (dot > 0) fileName.substring(0, dot) else fileName
        val ext = if (dot > 0) fileName.substring(dot) else ""
        var name = fileName
        for (i in 1..99) {
            if (!File(dir, name).exists()) return name
            name = "$base(${i})$ext"
        }
        return "$base$ext"
    }

    /**
     * 导出原片到缓存并用其他应用打开（弹出系统选择器）。
     * 同一文件已缓存则直接复用，不再重复下载。
     */
    suspend fun openWith(ctx: Context, api: LumoApi,
                         assetId: String, fileName: String): String {
        val dir = File(ctx.cacheDir, "exports").apply { mkdirs() }
        val dest = File(dir, "${assetId.take(8)}_$fileName")
        return try {
            if (!dest.exists() || dest.length() == 0L) {
                api.downloadFile(assetId, dest)
            }
            val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", dest)
            val intent = Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, mimeOf(fileName))
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            ctx.startActivity(Intent.createChooser(intent, "用其他应用打开"))
            ""
        } catch (e: Exception) {
            "打开失败：${e.message ?: "未知错误"}"
        }
    }

    /** 按扩展名猜 MIME 类型（打开/分享用）。 */
    private fun mimeOf(fileName: String): String = when (val ext =
            fileName.substringAfterLast('.', "").lowercase()) {
        "png" -> "image/png"
        "gif" -> "image/gif"
        "webp" -> "image/webp"
        "heic", "heif" -> "image/heic"
        "bmp" -> "image/bmp"
        "mp4", "m4v" -> "video/mp4"
        "mov" -> "video/quicktime"
        "3gp", "3gpp" -> "video/3gpp"
        "webm" -> "video/webm"
        "mkv" -> "video/x-matroska"
        else -> "image/jpeg"
    }
}
