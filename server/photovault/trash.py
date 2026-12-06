"""回收站：软删除 + 过期清理。

- 删除 = trashed=True + deleted_at=now，文件原地保留（回收站视图可预览）
- 过期（trash_days，默认 30 天）后由后台线程清除索引记录与缩略图缓存
- 程序内的一切删除/清理都绝不删除用户文件；
  真正删除文件只有查看器里的「删除照片文件」按钮（移入系统回收站）
"""
from __future__ import annotations

import threading
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from .config import settings
from .db import get_session
from .models import Asset

log = logging.getLogger("photovault.trash")


def resolve_stored(path_str: str) -> Path:
    from .storage import resolve_stored as _resolve
    return _resolve(path_str)


# ---------- 备份墓碑（tombstone） ----------

def tombstone_hashes(db, hashes: list[str], sizes: dict[str, int] | None = None,
                     source: str = "trash") -> int:
    """把内容哈希写入墓碑表（幂等，已有则跳过）。返回新打碑数量。"""
    from .models import DeletedHash

    n = 0
    for h in hashes:
        if not h:
            continue
        if db.get(DeletedHash, h) is None:
            db.add(DeletedHash(content_hash=h, size=(sizes or {}).get(h, 0), source=source))
            n += 1
    return n


def untombstone_hashes(db, hashes: list[str]) -> int:
    """撤销墓碑（回收站还原时调用：照片又要了，恢复放行）。"""
    from .models import DeletedHash

    n = 0
    for h in hashes:
        row = db.get(DeletedHash, h)
        if row is not None:
            db.delete(row)
            n += 1
    return n


def is_tombstoned(db, content_hash: str) -> bool:
    from .models import DeletedHash
    return db.get(DeletedHash, content_hash) is not None


def reconcile_originals(max_scan: int = 200000) -> int:
    """启动对账：库里有索引（非回收站）但磁盘上文件已没了 → 判定为外部删除。

    打墓碑 + 移入回收站索引（保留可见性，可从回收站看到记录）。
    返回处理数量。originals 根目录不存在时跳过（防网络盘瞬断误判）。
    """
    from .storage import current_root, resolve_stored as _resolve
    from .models import DeletedHash

    root = current_root()
    if not root.exists():
        log.warning("对账跳过：根目录 %s 不存在", root)
        return 0
    with get_session() as db:
        rows = db.execute(
            select(Asset).where(Asset.trashed.is_(False))
        ).scalars().all()
        if len(rows) > max_scan:
            log.warning("对账跳过：条目过多（%d）", len(rows))
            return 0
        missing = []
        for a in rows:
            if Path(a.stored_path).is_absolute():
                continue  # 原地索引（可能在网络盘）由导入文件夹扫描的清理逻辑负责
            try:
                if not _resolve(a.stored_path).exists():
                    missing.append(a)
            except OSError:
                continue
        if not missing:
            return 0
        hashes = [a.content_hash for a in missing]
        tombstone_hashes(db, hashes,
                         sizes={a.content_hash: a.size for a in missing},
                         source="reconcile")
        for a in missing:
            a.trashed = True
            a.deleted_at = datetime.now(timezone.utc)
        db.commit()
        log.info("对账：%d 个条目文件缺失，已打墓碑并移入回收站", len(missing))
        return len(missing)


def purge_expired(db) -> int:
    """清除超过保留期的回收站资产索引（不动磁盘文件），返回清理数量。"""
    deadline = datetime.now(timezone.utc) - timedelta(days=settings.trash_days)
    rows = db.execute(
        select(Asset).where(Asset.trashed.is_(True), Asset.deleted_at.is_not(None),
                            Asset.deleted_at < deadline)
    ).scalars().all()
    n = 0
    for asset in rows:
        _delete_cruft(asset)
        db.delete(asset)
        n += 1
    if n:
        db.commit()
        log.info("回收站清理: 清除 %d 项索引（文件保留）", n)
    return n


def _delete_cruft(asset: Asset) -> None:
    """只删除程序生成的缩略图缓存；用户文件一律不动。

    缩略图可随时再生，删除失败（如被安全策略拦截）不应阻塞业务流程——尽力而为。
    """
    if asset.thumb_rel:
        from .thumbnails import thumb_path_for
        for size in (settings.thumb_small, settings.thumb_large):
            try:
                tp = thumb_path_for(asset.thumb_rel, size)
                tp.unlink(missing_ok=True)
            except BaseException as e:   # noqa: BLE001 缓存清理失败不影响主流程
                # 注意必须接 BaseException：宿主安全策略超阈值时会抛 SystemExit
                log.warning("缩略图清理跳过 %s: %r", asset.thumb_rel, e)


def recycle_file(path_str: str) -> None:
    """把文件移入 Windows 系统回收站（ctypes 调 SHFileOperationW，无第三方依赖）。

    注意：UNC 网络路径（NAS）不支持回收站，会被直接永久删除——调用方需先告知用户。
    """
    import sys
    if sys.platform != "win32":
        raise OSError("仅支持 Windows")
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40       # 允许撤销 → 进回收站
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = str(path_str) + "\0"     # 双 NUL 结尾（ctypes 自动补第二个）
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI

    # 错误码 32（ERROR_SHARING_VIOLATION）：文件被瞬时占用——刚入库时 Defender
    # 扫描/缩略图生成/ffmpeg 元数据提取都握着句柄，几秒内会自行释放，重试即可。
    last_err = 0
    import time
    for attempt in range(6):            # 最多 ~9s
        op.fAnyOperationsAborted = False
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res == 0:
            if op.fAnyOperationsAborted:
                raise OSError("移入系统回收站被系统中止")
            return
        last_err = res
        if res != 32:
            break
        time.sleep(1.5 * (attempt + 1))
    raise OSError(f"移入系统回收站失败，错误码 {last_err}")


def _loop() -> None:
    import time
    while True:
        try:
            with get_session() as db:
                purge_expired(db)
        except Exception:  # noqa: BLE001
            log.exception("回收站清理任务异常")
        time.sleep(3600)


def start_purge_loop() -> None:
    threading.Thread(target=_loop, daemon=True, name="trash-purge").start()
