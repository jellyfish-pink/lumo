"""备份存储位置：originals 目录可自定义 + 双根查找。

- current_root()：新备份的落盘根目录（未设置时 = data/originals）
- legacy_roots()：历史根目录列表（改过位置后旧照片仍从原位置读取）
- resolve_stored()：统一收口所有「stored_path → 磁盘绝对路径」的解析，
  library/trash/dav/video_meta 一律走这里，不再直接拼 settings.originals_dir

设置存在 settings 表（key=originals_root / originals_roots_legacy），内存缓存，
改位置后调 refresh() 即时生效，无需重启。
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from .config import settings

log = logging.getLogger("photovault.storage")

_LOCK = threading.Lock()
_custom: Path | None = None      # 用户设置的自定义根目录（绝对路径）
_legacy: list[Path] = []         # 历史根目录（按时间新→旧排列）

_KEY_CURRENT = "originals_root"
_KEY_LEGACY = "originals_roots_legacy"


def load_from_db(db) -> None:
    """启动时从 settings 表加载（db 为 SQLAlchemy Session）。"""
    global _custom, _legacy
    from .models import Setting

    cur = db.get(Setting, _KEY_CURRENT)
    leg = db.get(Setting, _KEY_LEGACY)
    with _LOCK:
        _custom = Path(cur.value) if cur and cur.value.strip() else None
        try:
            _legacy = [Path(p) for p in json.loads(leg.value)] if leg else []
        except (ValueError, TypeError):
            _legacy = []
        log.info("存储位置: current=%s legacy=%s", _custom, [str(p) for p in _legacy])


def refresh(db) -> None:
    """设置变更后刷新内存缓存。"""
    load_from_db(db)


def current_root() -> Path:
    """新备份的落盘根目录。"""
    with _LOCK:
        if _custom is not None:
            return _custom
    return settings.originals_dir


def legacy_roots() -> list[Path]:
    with _LOCK:
        return list(_legacy)


def resolve_stored(path_str: str) -> Path:
    """stored_path → 磁盘绝对路径。绝对路径直接返回；相对路径按 当前根→历史根 顺序探测。"""
    p = Path(path_str)
    if p.is_absolute():
        return p
    # 先精确探测：文件实际在哪个根下
    roots = [current_root(), *legacy_roots(), settings.originals_dir]
    for root in roots:
        cand = root / p
        if cand.exists():
            return cand
    # 都不存在时按当前根返回（保持旧行为：新入库文件必然在当前根）
    return current_root() / p


def set_custom_root(db, path_str: str | None) -> None:
    """切换存储根目录（不迁移存量文件；旧根进入 legacy 列表）。"""
    from .models import Setting

    global _custom, _legacy
    path_str = (path_str or "").strip() or None
    cur_row = db.get(Setting, _KEY_CURRENT)
    leg_row = db.get(Setting, _KEY_LEGACY)
    old = Path(cur_row.value) if cur_row and cur_row.value.strip() else None
    new = Path(path_str) if path_str else None

    legacy: list[Path] = []
    if leg_row:
        try:
            legacy = [Path(p) for p in json.loads(leg_row.value)]
        except (ValueError, TypeError):
            legacy = []

    # 旧自定义根退出 current → 进入 legacy（默认 data/originals 永远兜底，不入列表）
    if old is not None and (new is None or old != new) and old not in legacy \
            and old != settings.originals_dir:
        legacy.insert(0, old)

    if cur_row is None:
        db.add(Setting(key=_KEY_CURRENT, value=path_str or ""))
    else:
        cur_row.value = path_str or ""
    if leg_row is None:
        db.add(Setting(key=_KEY_LEGACY, value=json.dumps([str(p) for p in legacy])))
    else:
        leg_row.value = json.dumps([str(p) for p in legacy])

    with _LOCK:
        _custom = new
        _legacy = legacy
    # 确保新根存在
    if new is not None:
        new.mkdir(parents=True, exist_ok=True)


def status() -> dict:
    """给设置页展示用。"""
    with _LOCK:
        return {
            "current": str(_custom) if _custom else str(settings.originals_dir),
            "custom": _custom is not None,
            "legacy": [str(p) for p in _legacy],
            "default": str(settings.originals_dir),
        }
