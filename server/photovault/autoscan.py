"""导入文件夹定时自动扫描。

- 开关与间隔存放在 settings 表（auto_scan_enabled / auto_scan_interval_min），
  由 Web 设置页通过 /api/system/settings 读写
- 后台线程每 30 秒检查一次是否到期；到期则对每个导入目录依次触发重扫
  （复用 ImportManager，管理页能看到进度），全部完成后再记录本轮时间
- 重扫本身有轻量跳过：大小与路径（或名称）都没变的文件直接略过，不重算哈希
- 同一时刻只允许一轮自动扫描；手动导入进行中的目录本轮跳过
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import select

from .db import get_session
from .folder_import import import_manager
from .models import ImportFolder, Setting

log = logging.getLogger("photovault.autoscan")

DEFAULT_ENABLED = True
DEFAULT_INTERVAL_MIN = 60          # 默认每 60 分钟
CHECK_TICK_SECONDS = 30            # 到期检查的轮询周期
MIN_INTERVAL_MIN = 5               # 间隔下限（避免 NAS 频繁全目录枚举）
MAX_INTERVAL_MIN = 1440            # 上限 24 小时


def _get(db, key: str) -> str | None:
    return db.get(Setting, key).value if db.get(Setting, key) else None


def get_setting(db, key: str) -> str | None:
    row = db.get(Setting, key)
    return row.value if row else None


def set_setting(db, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value
    db.commit()


def read_config(db) -> dict:
    enabled = get_setting(db, "auto_scan_enabled")
    interval = get_setting(db, "auto_scan_interval_min")
    last = get_setting(db, "auto_scan_last") or ""
    try:
        iv = int(interval)
    except (TypeError, ValueError):
        iv = DEFAULT_INTERVAL_MIN
    iv = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, iv))
    return {"enabled": (enabled is None and DEFAULT_ENABLED) or enabled == "1",
            "interval_min": iv, "last": last}


def run_scan_cycle() -> None:
    """对所有导入目录依次重扫一遍（串行，等待每个完成再下一个）。"""
    with get_session() as db:
        folders = db.execute(select(ImportFolder)).scalars().all()
    for f in folders:
        prog = import_manager.get(f.id)
        if prog and prog.state in ("scanning", "ingesting"):
            log.info("自动扫描跳过 %s（手动任务进行中）", f.path)
            continue
        import_manager.start(f)
        while True:
            p = import_manager.get(f.id)
            if p is None or p.state in ("done", "error"):
                break
            time.sleep(2)
        p = import_manager.get(f.id)
        log.info("自动扫描完成 %s: 新增 %d / 重复 %d / 跳过 %d / 错误 %s",
                 f.path, p.stored if p else -1, p.duplicates if p else -1,
                 p.skipped if p else -1, p.message if p and p.state == "error" else "-")


def _parse_iso(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _loop() -> None:
    time.sleep(15)                      # 等应用起稳
    while True:
        try:
            with get_session() as db:
                cfg = read_config(db)
            due = False
            if cfg["enabled"]:
                last = _parse_iso(cfg["last"])
                if last is None:
                    due = True          # 从未扫过 → 启动后先扫一轮
                else:
                    elapsed = (datetime.now(timezone.utc) - last).total_seconds()
                    due = elapsed >= cfg["interval_min"] * 60
            if due:
                with get_session() as db:
                    set_setting(db, "auto_scan_last",
                                datetime.now(timezone.utc).isoformat())
                log.info("定时扫描开始（间隔 %d 分钟）", cfg["interval_min"])
                run_scan_cycle()
        except Exception:               # noqa: BLE001
            log.exception("定时扫描任务异常")
        time.sleep(CHECK_TICK_SECONDS)


def start_autoscan_loop() -> None:
    threading.Thread(target=_loop, daemon=True, name="autoscan").start()
