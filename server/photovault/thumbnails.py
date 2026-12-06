"""缩略图生成（两档：256 墙面 + 1024 预览）与视频封面抽帧。"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

from .config import settings
from .media import HAS_HEIF

log = logging.getLogger("photovault.thumbs")


def thumb_path_for(asset_rel: str, size: int) -> Path:
    """thumbnails/2026/2026-03/IMG_xxx_256.jpg"""
    rel = Path(asset_rel)
    return settings.thumbs_dir / rel.with_name(f"{rel.stem}_{size}.jpg")


def _ensure_parent(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)


def ensure_photo_thumbs(source: Path, asset_rel: str) -> tuple[Path | None, Path | None]:
    """确保 (small, large) 缩略图存在：已有直接返回，缺失才现场生成（自愈）。"""
    small_t = thumb_path_for(asset_rel, settings.thumb_small)
    large_t = thumb_path_for(asset_rel, settings.thumb_large)
    if small_t.exists() and large_t.exists():
        return small_t, large_t
    return generate_photo_thumbs(source, asset_rel)


def generate_photo_thumbs(source: Path, asset_rel: str) -> tuple[Path | None, Path | None]:
    """返回 (small, large) 缩略图路径，失败返回 None。"""
    small_t, large_t = thumb_path_for(asset_rel, settings.thumb_small), thumb_path_for(asset_rel, settings.thumb_large)
    try:
        with Image.open(source) as im:
            if HAS_HEIF:
                pass
            im = im.convert("RGB")
            for target, box in ((small_t, settings.thumb_small), (large_t, settings.thumb_large)):
                im.thumbnail((box, box))
                _ensure_parent(target)
                im.save(target, "JPEG", quality=85)
        return small_t, large_t
    except Exception as e:  # noqa: BLE001
        # v1.14.6：不再静默吞掉——批量失败时必须能在日志里定位（曾致 7000+ 张缺缩略图）
        log.warning("缩略图生成失败 %s: %s", source.name, e)
        return None, None


def generate_video_poster(source: Path, asset_rel: str, at_seconds: float = 1.0) -> Path | None:
    """用 ffmpeg 抽取视频封面帧；ffmpeg 不可用则返回 None（前端降级为图标）。"""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return None
    large_t = thumb_path_for(asset_rel, settings.thumb_large)
    small_t = thumb_path_for(asset_rel, settings.thumb_small)
    _ensure_parent(large_t)
    try:
        subprocess.run(
            [ffmpeg, "-y", "-ss", str(at_seconds), "-i", str(source), "-frames:v", "1",
             "-vf", f"scale={settings.thumb_large}:-2", str(large_t)],
            capture_output=True, timeout=60,
        )
        if large_t.exists():
            # small 直接从 large 缩
            with Image.open(large_t) as im:
                im = im.convert("RGB")
                im.thumbnail((settings.thumb_small, settings.thumb_small))
                _ensure_parent(small_t)
                im.save(small_t, "JPEG", quality=85)
            return large_t
    except Exception as e:  # noqa: BLE001
        log.warning("视频封面抽帧失败 %s: %s", source.name, e)
    return None


def _find_ffmpeg() -> str | None:
    import shutil
    if settings.ffmpeg_path:
        p = Path(settings.ffmpeg_path)
        p = p / "ffmpeg.exe" if p.is_dir() else p
        if p.exists():
            return str(p)
    return shutil.which("ffmpeg")


def video_placeholder(size: int) -> Path:
    """无 ffmpeg / 抽帧失败时的视频占位图（深灰底 + ▶），按尺寸缓存到磁盘。"""
    p = settings.thumbs_dir / "_placeholder" / f"video_{size}.jpg"
    if not p.exists():
        im = Image.new("RGB", (size, size), (26, 28, 33))
        d = ImageDraw.Draw(im)
        w = size // 7
        cx, cy = size / 2, size / 2
        d.polygon([(cx - w / 2, cy - w), (cx - w / 2, cy + w), (cx + w, cy)],
                  fill=(235, 235, 235))
        p.parent.mkdir(parents=True, exist_ok=True)
        im.save(p, "JPEG", quality=85)
    return p
