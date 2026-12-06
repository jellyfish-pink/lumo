"""历史文件夹导入：后台扫描 + 原地索引/收编入库两种模式。"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_session
from .ingest import ingest_file
from .models import Asset, ImportFolder
from .media import is_photo, is_video

log = logging.getLogger("photovault.import")


@dataclass
class ImportProgress:
    folder_id: str
    path: str
    mode: str
    total: int = 0
    scanned: int = 0
    stored: int = 0
    duplicates: int = 0
    skipped: int = 0
    state: str = "scanning"   # scanning | ingesting | done | error
    message: str = ""
    cancel: bool = False


class ImportManager:
    """单例：串行导入队列。

    SQLite 单写者：导入全程持有写事务，并发第二个导入会锁库失败，
    因此所有导入任务排队由唯一 worker 线程依次执行（FIFO）。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: dict[str, ImportProgress] = {}
        self._queue: list[str] = []          # 等待执行的 folder_id（FIFO）
        self._active: str | None = None      # 正在执行的 folder_id
        self._worker: threading.Thread | None = None

    def start(self, folder: ImportFolder) -> None:
        """把文件夹加入导入队列。若已在排队/执行中则忽略（避免重复扫描）。"""
        with self._lock:
            p = self._progress.get(folder.id)
            if p is not None and p.state in ("queued", "scanning", "ingesting"):
                return   # 已在队列中或正在执行
            p = ImportProgress(folder_id=folder.id, path=folder.path, mode=folder.mode)
            p.state = "queued"
            self._progress[folder.id] = p
            self._queue.append(folder.id)
            self._ensure_worker_locked()

    def _ensure_worker_locked(self) -> None:
        """调用方需持有 _lock。worker 空闲退出后由下次 start 重新拉起。"""
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._worker_loop, daemon=True,
                                            name="import-worker")
            self._worker.start()

    def get(self, folder_id: str) -> ImportProgress | None:
        with self._lock:
            return self._progress.get(folder_id)

    def queue_position(self, folder_id: str) -> int:
        """排队位置（1 开始）；不在队列返回 0。"""
        with self._lock:
            try:
                return self._queue.index(folder_id) + 1
            except ValueError:
                return 0

    def cancel(self, folder_id: str) -> bool:
        with self._lock:
            p = self._progress.get(folder_id)
            if p is None:
                return False
            if p.state == "queued":
                # 还没开始：直接出队并标记取消
                if folder_id in self._queue:
                    self._queue.remove(folder_id)
                p.state, p.message = "done", "已取消"
                return True
            if p.state in ("scanning", "ingesting"):
                p.cancel = True
                return True
        return False

    # ---- worker ----

    def _worker_loop(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._active = None
                    self._worker = None    # 允许下次 start 重新拉起
                    return
                fid = self._queue.pop(0)
                p = self._progress.get(fid)
                if p is None or p.cancel:
                    if p is not None:
                        p.state, p.message = "done", "已取消"
                    continue
                self._active = fid
                p.state = "scanning"
            self._run(p)
            with self._lock:
                self._active = None

    # ---- worker ----

    @staticmethod
    def _alt_form(f: Path, root: Path) -> str | None:
        """映射盘下的文件给出 realpath 形式的另一种路径写法（UNC ↔ 盘符）。"""
        root_norm = os.path.normpath(str(root))
        try:
            root_real = os.path.normpath(os.path.realpath(root_norm))
        except OSError:
            return None
        if root_real == root_norm:
            return None
        try:
            rel = f.relative_to(root)
        except ValueError:
            return None
        return str(root_real / rel)

    def _run(self, p: ImportProgress) -> None:
        try:
            root = Path(p.path)
            if not root.exists():
                p.state, p.message = "error", "目录不存在"
                return
            files = [f for f in root.rglob("*") if f.is_file() and (is_photo(f) or is_video(f))]
            p.total = len(files)
            p.state = "ingesting"
            in_place = p.mode == "in_place"

            with get_session() as session:
                folder = session.execute(
                    select(ImportFolder).where(ImportFolder.id == p.folder_id)
                ).scalar_one_or_none()
                if folder is None:
                    p.state, p.message = "error", "导入记录不存在"
                    return

                # 预载已知文件（路径/名称 + 大小）：大小都没变的文件直接跳过，
                # 不重新读盘算哈希，让定时重扫在几万张照片上也可接受
                known: set[tuple[str, int]] = set()
                if in_place:
                    for sp, sz in session.execute(
                        select(Asset.stored_path, Asset.size)
                        .where(Asset.trashed.is_(False))
                    ):
                        known.add((str(sp).lower(), sz))
                else:
                    for oname, sz in session.execute(
                        select(Asset.original_name, Asset.size)
                        .where(Asset.trashed.is_(False),
                               Asset.import_folder_id == folder.id)
                    ):
                        known.add((str(oname).lower(), sz))

                for f in files:
                    if p.cancel:
                        p.state, p.message = "done", "已取消"
                        return
                    try:
                        st = f.stat()
                    except OSError:
                        st = None
                    size = st.st_size if st else -1
                    if in_place:
                        # 盘符注册的目录，库里存的可能是 realpath（UNC）形式，
                        # 两种写法都比对一次
                        k1 = (str(f).lower(), size)
                        alt = self._alt_form(f, root)
                        hit = k1 in known or (alt is not None
                                              and (alt.lower(), size) in known)
                    else:
                        hit = (f.name.lower(), size) in known
                    if hit:
                        p.scanned += 1
                        p.skipped += 1
                        continue
                    result = ingest_file(session, f, source="import", in_place=in_place,
                                         import_folder_id=folder.id)
                    # 逐文件提交：绝不让单个大事务长时间握住 SQLite 写锁，
                    # 否则与人物索引等并发写操作互相等待（曾致 database is locked）
                    session.commit()
                    p.scanned += 1
                    if result.status == "stored":
                        p.stored += 1
                    elif result.status == "duplicate":
                        p.duplicates += 1
                    else:
                        p.skipped += 1

                # 外部删除清理（仅映射目录模式）：库里有索引、磁盘上文件已没了
                # → 自动移入回收站（可在回收站恢复）。
                # 防护：仅当本次扫描确实读到了文件（files 非空）才执行，
                # 避免网络盘瞬断/目录暂时不可读时把全库误判为丢失。
                pruned = 0
                if in_place and files:
                    root_norm = os.path.normpath(str(root))
                    try:
                        root_real = os.path.normpath(os.path.realpath(root_norm))
                    except OSError:
                        root_real = root_norm
                    rows = session.execute(
                        select(Asset).where(
                            Asset.import_folder_id == folder.id,
                            Asset.trashed.is_(False),
                        )
                    ).scalars().all()
                    for a in rows:
                        sp = os.path.normpath(str(a.stored_path))
                        candidates = {sp.lower()}
                        # 盘符 ↔ UNC 双写法互查（库里存的是哪种写法不确定）
                        for base_src, base_alt in ((root_norm, root_real),
                                                   (root_real, root_norm)):
                            try:
                                rel = os.path.relpath(sp, base_src)
                            except ValueError:
                                continue
                            if rel.startswith(".."):
                                continue
                            candidates.add(
                                os.path.normpath(os.path.join(base_alt, rel)).lower())
                        if not any(os.path.exists(c) for c in candidates):
                            a.trashed = True
                            a.deleted_at = datetime.now(timezone.utc)
                            from .trash import tombstone_hashes
                            tombstone_hashes(session, [a.content_hash],
                                             sizes={a.content_hash: a.size},
                                             source="import_prune")
                            pruned += 1
                    if pruned:
                        log.info("外部删除清理：%d 个条目移入回收站（%s）", pruned, folder.path)

                folder.last_scan_at = datetime.now(timezone.utc)
            if pruned:
                p.message = f"完成，另有 {pruned} 个外部删除的条目已自动移入回收站"
            p.state = "done"
        except Exception as e:  # noqa: BLE001
            p.state, p.message = "error", str(e)


import_manager = ImportManager()
