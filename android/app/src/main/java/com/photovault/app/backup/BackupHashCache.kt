package com.photovault.app.backup

import android.content.Context

/**
 * SHA-256 指纹缓存（v0.9.15）：
 * key = uri + 大小 + 修改时间，文件没变直接复用上次指纹。
 * 没有它，每次全量重扫（上次有失败项/改选相册后）都要重读全部文件，
 * GB 级 DJI 视频叠加夜间 Doze 降频 = 扫一整夜的根本原因。
 */
object BackupHashCache {

    private const val FILE = "hashcache"
    private const val MAX_ENTRIES = 30000   // 超过整体清空（清空后靠服务端身份合并守卫防重复入库）

    private val mem = LinkedHashMap<String, String>()
    @Volatile private var loaded = false
    private var dirty = 0

    private fun prefs(ctx: Context) =
        ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    private fun load(ctx: Context) {
        if (loaded) return
        synchronized(mem) {
            if (!loaded) {
                mem.clear()
                mem.putAll(prefs(ctx).all.filterValues { it is String }
                    .mapValues { it.value as String })
                loaded = true
            }
        }
    }

    fun get(ctx: Context, key: String): String? {
        load(ctx)
        synchronized(mem) { return mem[key] }
    }

    fun put(ctx: Context, key: String, sha256: String) {
        load(ctx)
        synchronized(mem) {
            if (mem[key] == sha256) return
            mem[key] = sha256
            if (mem.size > MAX_ENTRIES) {   // 简单防膨胀：整体清空
                mem.clear()
                prefs(ctx).edit().clear().apply()
            }
            dirty++
            // 每 20 条落盘一次；flush() 在运行结束时兜底
            if (dirty >= 20) flush(ctx)
        }
    }

    fun flush(ctx: Context) {
        synchronized(mem) {
            if (dirty == 0) return
            val ed = prefs(ctx).edit().clear()
            mem.forEach { (k, v) -> ed.putString(k, v) }
            ed.apply()
            dirty = 0
        }
    }
}
