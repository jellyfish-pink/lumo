"""视频时长自动回填（启动时后台执行）。

旧版本依赖 ffprobe 提取视频时长，未装 ffmpeg 的机器上 duration_s 全为 null。
此处用容器级降级解析（MP4/MOV 读 mvhd，AVI 读 avih/strh）补齐，
只处理缺失项，静默失败，不影响服务启动。
"""
from __future__ import annotations

import threading
from pathlib import Path

from photovault.config import settings
from photovault.db import SessionLocal
from photovault.media import parse_media
from photovault.models import Asset


def backfill_missing_durations() -> tuple[int, int]:
    """回填 duration_s 为空的视频，返回 (成功数, 跳过数)。"""
    session = SessionLocal()
    done = miss = 0
    try:
        assets = session.query(Asset).filter(
            Asset.media_type == "video", Asset.duration_s.is_(None)
        ).all()
        for a in assets:
            from .storage import resolve_stored
            p = resolve_stored(a.stored_path)
            try:
                if not p.exists():
                    miss += 1
                    continue
                info = parse_media(p)
                if info.duration_s:
                    a.duration_s = info.duration_s
                    done += 1
                else:
                    miss += 1
            except Exception:  # noqa: BLE001
                miss += 1
        session.commit()
    finally:
        session.close()
    return done, miss


def start_duration_backfill() -> None:
    """启动后台线程执行回填（daemon，不阻塞服务）。"""

    def _run() -> None:
        try:
            done, miss = backfill_missing_durations()
            if done or miss:
                print(f"[backfill] 视频时长回填完成: 成功 {done}, 跳过 {miss}")
        except Exception as e:  # noqa: BLE001
            print(f"[backfill] 视频时长回填失败: {e}")

    threading.Thread(target=_run, name="pv-duration-backfill", daemon=True).start()


# ---------- faststart 重封装（v1.14.3，仅新入库视频） ----------

def _needs_faststart(p: Path) -> bool:
    """解析 MP4/MOV 顶层 atom：mdat 排在 moov 前面 = moov 在文件尾部。

    浏览器遇到尾部 moov 会退化成整段预取（拖慢播放、卡住删除），需要重排；
    已是 faststart 的文件直接跳过。解析失败按"不需要"处理（宁可不动文件）。
    """
    try:
        size = p.stat().st_size
        pos = 0
        with p.open("rb") as f:
            for _ in range(16):   # 顶层 atom 数量有限，防异常文件死循环
                f.seek(pos)
                head = f.read(8)
                if len(head) < 8:
                    return False
                atom_size = int.from_bytes(head[:4], "big")
                atom_type = head[4:8]
                if atom_size == 1:              # 64 位扩展长度
                    atom_size = int.from_bytes(f.read(8), "big")
                elif atom_size == 0:            # 0 = 到文件尾
                    atom_size = size - pos
                if atom_size < 8:
                    return False
                if atom_type == b"moov":
                    return False                # moov 在前，已是 faststart
                if atom_type == b"mdat":
                    return True                 # mdat 先出现 → moov 在尾
                pos += atom_size
        return False
    except OSError:
        return False


def ensure_faststart(p: Path) -> bool:
    """moov 在尾的 MP4 重排为 faststart（-c copy 纯搬运，不重编码，画质无损）。

    只对刚复制进 originals 的文件调用（绝不改用户导入文件夹里的原文件）。
    写临时文件 + 原子替换，失败保留原文件。返回是否实际重排。
    """
    if p.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        return False
    if not _needs_faststart(p):
        return False
    from .thumbnails import _find_ffmpeg
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return False
    import subprocess
    tmp = p.with_name(p.stem + ".faststart.tmp.mp4")
    try:
        r = subprocess.run(
            [ffmpeg, "-y", "-i", str(p), "-c", "copy",
             "-movflags", "+faststart", str(tmp)],
            capture_output=True, timeout=600,
        )
        if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return False
        # 内容不变但字节布局变了——替换后文件仍是同一内容，哈希不变
        tmp.replace(p)
        return True
    except Exception:  # noqa: BLE001 重排失败不影响入库，保留原文件
        tmp.unlink(missing_ok=True)
        return False
    finally:
        tmp.unlink(missing_ok=True)
