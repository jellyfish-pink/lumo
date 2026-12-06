"""历史文件夹导入 API。"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..folder_import import import_manager
from ..models import Asset, ImportFolder
from .system import require_session

log = logging.getLogger("photovault.import")

router = APIRouter(prefix="/api/imports", tags=["imports"])


@router.get("")
def list_folders(db: Session = Depends(get_db), _: None = Depends(require_session)) -> list[dict]:
    rows = db.execute(select(ImportFolder).order_by(ImportFolder.added_at.desc())).scalars().all()
    result = []
    for f in rows:
        p = import_manager.get(f.id)
        result.append({
            "id": f.id, "path": f.path, "mode": f.mode, "watch": f.watch,
            "last_scan_at": f.last_scan_at.isoformat() if f.last_scan_at else None,
            "progress": ({"total": p.total, "scanned": p.scanned, "stored": p.stored,
                          "duplicates": p.duplicates, "skipped": p.skipped, "state": p.state,
                          "queue_pos": import_manager.queue_position(f.id) if p.state == "queued" else 0,
                          "message": p.message} if p else None),
        })
    return result


class AddBody(BaseModel):
    path: str
    mode: str = "in_place"   # in_place | adopt


@router.post("")
def add_folder(body: AddBody, db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    path = Path(body.path)
    if not path.exists() or not path.is_dir():
        raise HTTPException(400, f"目录不存在: {body.path}")
    if body.mode not in ("in_place", "adopt"):
        raise HTTPException(400, "mode 仅支持 in_place / adopt")
    exists = db.execute(select(ImportFolder).where(ImportFolder.path == str(path))).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "该文件夹已在导入列表中")
    folder = ImportFolder(path=str(path), mode=body.mode)
    db.add(folder)
    db.commit()
    import_manager.start(folder)
    return {"id": folder.id, "status": "started"}


@router.post("/{folder_id}/rescan")
def rescan(folder_id: str, db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    folder = db.get(ImportFolder, folder_id)
    if folder is None:
        raise HTTPException(404, "导入记录不存在")
    import_manager.start(folder)
    return {"status": "started"}


@router.post("/{folder_id}/cancel")
def cancel(folder_id: str, _: None = Depends(require_session)) -> dict:
    if not import_manager.cancel(folder_id):
        raise HTTPException(400, "任务不在运行中")
    return {"status": "cancelling"}


def _norm_win(p: str) -> str:
    """Windows 路径归一化：分隔符统一、去尾分隔符、小写比对。"""
    import os
    return os.path.normpath(str(p)).rstrip("\\/").lower()


def _match_survivor(asset_path: str, survivors: list[tuple[ImportFolder, list[str]]]) -> ImportFolder | None:
    """资产文件路径落在哪个幸存目录之下（路径段边界前缀比对）。

    返回匹配到的最深目录（嵌套时归属最精确者）；都不覆盖返回 None。
    盘符注册的目录可能对应 realpath（UNC）写法，两种形式都参与比对。
    """
    import os
    ap = _norm_win(asset_path)
    best: ImportFolder | None = None
    best_len = -1
    for folder, roots in survivors:
        for root in roots:
            if ap == root or ap.startswith(root + "\\"):
                if len(root) > best_len:
                    best, best_len = folder, len(root)
    return best


@router.delete("/{folder_id}")
def remove_folder(folder_id: str, db: Session = Depends(get_db),
                  _: None = Depends(require_session)) -> dict:
    """移除导入文件夹：删除导入记录；名下资产先做覆盖裁决——

    文件路径仍被其他导入目录覆盖（嵌套子目录场景）→ 保留索引并改挂到该目录；
    不被任何幸存目录覆盖 → 彻底删除索引（不进回收站），磁盘文件一律保留。
    adopt 模式的文件已收编进 originals，路径不在任何导入目录下，按原行为清索引。
    """
    from .library import _delete_asset_row
    from ..trash import _delete_cruft
    folder = db.get(ImportFolder, folder_id)
    if folder is None:
        raise HTTPException(404, "导入记录不存在")
    import_manager.cancel(folder_id)   # 若扫描中则请求停止（尽力而为）

    # 幸存根集合：每个目录给两种写法（注册路径 + realpath，盘符 ↔ UNC 互通）
    import os
    survivors: list[tuple[ImportFolder, list[str]]] = []
    for f in db.execute(select(ImportFolder)).scalars().all():
        if f.id == folder_id:
            continue
        roots = {_norm_win(f.path)}
        try:
            roots.add(_norm_win(os.path.realpath(str(f.path))))
        except OSError:
            pass
        survivors.append((f, list(roots)))

    assets = db.execute(
        select(Asset).where(Asset.import_folder_id == folder_id)
    ).scalars().all()
    removed = kept = 0
    for a in assets:
        hit = _match_survivor(a.stored_path, survivors) if survivors else None
        if hit is None:
            _delete_cruft(a)               # 顺带清掉程序生成的缩略图缓存
            _delete_asset_row(db, a)       # 删除资产行 + 相册/标签关联（不动文件）
            removed += 1
        else:
            a.import_folder_id = hit.id    # 仍被覆盖 → 改挂到幸存目录，索引保留
            kept += 1
    db.delete(folder)
    db.commit()
    log.info("移除导入目录 %s：删除索引 %d，因仍被覆盖保留 %d", folder.path, removed, kept)
    return {"status": "removed", "removed_assets": removed, "kept_assets": kept}
