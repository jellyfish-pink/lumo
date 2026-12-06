package com.photovault.app

import android.content.Context
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking

private val Context.dataStore by preferencesDataStore(name = "photovault_settings")

/**
 * 应用偏好：服务器地址、设备令牌、备份策略。
 * v1 用 DataStore + 同步读取占位（runBlocking 仅骨架用，正式迭代改 Flow）。
 */
object SettingsStore {
    private val KEY_HOST = stringPreferencesKey("host")
    private val KEY_TOKEN = stringPreferencesKey("token")
    private val KEY_BACKUP_PHOTOS = stringPreferencesKey("backup_photos")   // "true"/"false"
    private val KEY_BACKUP_VIDEOS = stringPreferencesKey("backup_videos")
    private val KEY_WIFI_ONLY = stringPreferencesKey("wifi_only")

    // ---- 备份功能（v1.14）----
    private val KEY_BACKUP_ENABLED = booleanPreferencesKey("backup_enabled")
    private val KEY_BACKUP_ALBUMS = stringSetPreferencesKey("backup_albums")   // RELATIVE_PATH 集合；空 = 全部
    private val KEY_RESCAN_PENDING = booleanPreferencesKey("rescan_pending")   // 相册改选后要求全量补扫
    private val KEY_DELETED_SET = stringSetPreferencesKey("deleted_hashes")    // 服务端墓碑的本地镜像
    private val KEY_DELETED_SEEN = intPreferencesKey("deleted_seen")           // 已读计数（避免重复弹提示）

    fun host(ctx: Context): String = runBlocking {
        ctx.dataStore.data.first()[KEY_HOST] ?: ""
    }

    fun token(ctx: Context): String = runBlocking {
        ctx.dataStore.data.first()[KEY_TOKEN] ?: ""
    }

    suspend fun savePairing(ctx: Context, host: String, token: String) {
        ctx.dataStore.edit {
            it[KEY_HOST] = host
            it[KEY_TOKEN] = token
        }
    }

    fun isPaired(ctx: Context): Boolean = token(ctx).isNotEmpty()

    /** 清空配对信息（重新配对/换服务器用）。 */
    suspend fun clearPairing(ctx: Context) {
        ctx.dataStore.edit {
            it.remove(KEY_HOST)
            it.remove(KEY_TOKEN)
        }
    }

    fun markPaired(ctx: Context) { /* 配对流程结束时调用，占位 */ }

    suspend fun backupPhotos(ctx: Context): Boolean =
        ctx.dataStore.data.first()[KEY_BACKUP_PHOTOS] ?: "true" == "true"

    suspend fun backupVideos(ctx: Context): Boolean =
        ctx.dataStore.data.first()[KEY_BACKUP_VIDEOS] ?: "true" == "true"

    suspend fun wifiOnly(ctx: Context): Boolean =
        ctx.dataStore.data.first()[KEY_WIFI_ONLY] ?: "true" == "true"

    suspend fun setBackupFlags(ctx: Context, photos: Boolean, videos: Boolean, wifiOnly: Boolean) {
        ctx.dataStore.edit {
            it[KEY_BACKUP_PHOTOS] = photos.toString()
            it[KEY_BACKUP_VIDEOS] = videos.toString()
            it[KEY_WIFI_ONLY] = wifiOnly.toString()
        }
    }

    // ---- 备份功能（v1.14）----

    suspend fun backupEnabled(ctx: Context): Boolean =
        ctx.dataStore.data.first()[KEY_BACKUP_ENABLED] ?: false

    suspend fun setBackupEnabled(ctx: Context, enabled: Boolean) {
        ctx.dataStore.edit { it[KEY_BACKUP_ENABLED] = enabled }
    }

    /** 选中的备份相册（RELATIVE_PATH 集合）；空集合 = 全部相册。 */
    suspend fun backupAlbums(ctx: Context): Set<String> =
        ctx.dataStore.data.first()[KEY_BACKUP_ALBUMS] ?: emptySet()

    suspend fun setBackupAlbums(ctx: Context, albums: Set<String>) {
        ctx.dataStore.edit {
            it[KEY_BACKUP_ALBUMS] = albums
            it[KEY_RESCAN_PENDING] = true   // 相册改选 → 下次备份全量补扫
        }
    }

    suspend fun rescanPending(ctx: Context): Boolean =
        ctx.dataStore.data.first()[KEY_RESCAN_PENDING] ?: false

    suspend fun clearRescanPending(ctx: Context) {
        ctx.dataStore.edit { it[KEY_RESCAN_PENDING] = false }
    }

    /** 服务端报告「已在 PC 删除」的哈希本地镜像：之后这些文件连清单都不再上报。 */
    suspend fun deletedHashes(ctx: Context): Set<String> =
        ctx.dataStore.data.first()[KEY_DELETED_SET] ?: emptySet()

    suspend fun addDeletedHashes(ctx: Context, hashes: Collection<String>) {
        if (hashes.isEmpty()) return
        ctx.dataStore.edit {
            it[KEY_DELETED_SET] = (it[KEY_DELETED_SET] ?: emptySet()) + hashes
        }
    }

    /** 备份页展示用：已被 PC 删除的照片总数。 */
    suspend fun deletedCount(ctx: Context): Int = deletedHashes(ctx).size

    /** 备份开关关闭时清空本地墓碑镜像（重新开启后由服务端重新下发）。 */
    suspend fun resetDeletedHashes(ctx: Context) {
        ctx.dataStore.edit {
            it.remove(KEY_DELETED_SET)
            it.remove(KEY_DELETED_SEEN)
        }
    }

    // ---- 主题："dark" / "light" / "system"（默认深色，延续历史观感） ----
    private val KEY_THEME = stringPreferencesKey("theme")

    /** 主题偏好实时流：设置页切换后立即生效，无需重启。 */
    fun themeFlow(ctx: Context): Flow<String> =
        ctx.dataStore.data.map { it[KEY_THEME] ?: "dark" }

    suspend fun theme(ctx: Context): String =
        ctx.dataStore.data.first()[KEY_THEME] ?: "dark"

    suspend fun setTheme(ctx: Context, theme: String) {
        ctx.dataStore.edit { it[KEY_THEME] = theme }
    }
}
