package com.photovault.app.backup

import android.content.Context
import android.provider.MediaStore

/** 手机相册（按目录）清单：备份相册选择用。 */
object MediaAlbums {

    data class Album(val key: String,      // RELATIVE_PATH，选择存储键
                     val name: String,     // 显示名（目录末段）
                     val count: Int)       // 媒体文件数

    /** 相册显示名：目录路径最后一段；根目录 → 相机。与 BackupWorker 口径一致。 */
    fun albumName(relPath: String): String {
        val seg = relPath.trimEnd('/').substringAfterLast('/', "").trim()
        return seg.ifEmpty { "相机" }
    }

    fun list(ctx: Context): List<Album> {
        val counts = LinkedHashMap<String, Int>()
        for (collection in arrayOf(
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
            MediaStore.Video.Media.EXTERNAL_CONTENT_URI,
        )) {
            ctx.contentResolver.query(
                collection,
                arrayOf(MediaStore.MediaColumns.RELATIVE_PATH),
                null, null, null,
            )?.use { cur ->
                while (cur.moveToNext()) {
                    val rel = cur.getString(0) ?: "DCIM/"
                    counts[rel] = (counts[rel] ?: 0) + 1
                }
            }
        }
        return counts.map { (rel, n) -> Album(rel, albumName(rel), n) }
            .sortedByDescending { it.count }
    }
}
