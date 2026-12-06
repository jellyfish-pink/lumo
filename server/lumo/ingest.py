"""入库管线：哈希 → 同名智能判重 → 年月落盘 → 缩略图 → EXIF → 地点 → 数据库。

同名冲突规则（大纲 v0.3）：
- 目标目录已存在同名文件且内容哈希一致 → 视为同一文件，跳过入库
- 哈希不一致 → 加短哈希后缀区分
"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .hashing import sha256_file, short_hash
from .media import parse_media
from .models import Asset, Tag
from .thumbnails import generate_photo_thumbs, generate_video_poster
from . import geocode


class IngestResult:
    __slots__ = ("asset_id", "status", "reason")

    def __init__(self, asset_id: str | None, status: str, reason: str = "") -> None:
        self.asset_id = asset_id
        self.status = status      # stored | duplicate | skipped
        self.reason = reason


def _month_dirs(captured_at: datetime | None, fallback_mtime: float) -> tuple[str, str]:
    """返回 (year, month) 目录名，拍摄时间缺失则用文件修改时间兜底。"""
    dt = captured_at or datetime.fromtimestamp(fallback_mtime)
    return f"{dt.year}", f"{dt.year}-{dt.month:02d}"


def _dest_path_for(session: Session, src: Path, content_hash: str, captured_at: datetime | None,
                   mtime: float) -> tuple[Path, str, bool]:
    """决定落盘路径。返回 (绝对路径, 相对路径, 是否与已有文件相同)。

    与已有物理文件相同（哈希一致）的情况：调用方应复用已有 Asset 的 stored_path，不再复制。
    """
    from .storage import current_root

    year, month = _month_dirs(captured_at, mtime)
    root = current_root()
    dest_dir = root / year / month
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / src.name

    if candidate.exists():
        existing_hash = sha256_file(candidate)
        if existing_hash == content_hash:
            # 同名且同一文件：直接跳过，不产生副本
            rel = str(candidate.relative_to(root))
            return candidate, rel, True
        # 真的不同文件：短哈希后缀
        stem, suffix = src.stem, src.suffix
        candidate = dest_dir / f"{stem}_{short_hash(content_hash)}{suffix}"
        n = 1
        while candidate.exists():
            candidate = dest_dir / f"{stem}_{short_hash(content_hash)}_{n}{suffix}"
            n += 1

    return candidate, str(candidate.relative_to(root)), False


def _find_existing_asset(session: Session, content_hash: str, size: int) -> Asset | None:
    """库内已有相同内容的 Asset（跨设备/重复备份去重）。"""
    stmt = select(Asset).where(Asset.content_hash == content_hash, Asset.size == size,
                               Asset.trashed.is_(False)).limit(1)
    return session.execute(stmt).scalar_one_or_none()


def ingest_file(session: Session, src: Path, *, source: str = "sync", in_place: bool = False,
                device_id: str | None = None, import_folder_id: str | None = None) -> IngestResult:
    """把一个文件纳入图库。幂等：重复内容返回 duplicate。

    in_place=True（原地索引）：文件留在原位置，只建索引；缩略图照常生成。
    """
    if not src.is_file():
        return IngestResult(None, "skipped", f"不是文件: {src}")

    size = src.stat().st_size
    content_hash = sha256_file(src)

    # 0) 墓碑拦截：PC 上已删除的内容，任何来源（手机备份/导入/WebDAV）都不再入库
    from .trash import is_tombstoned
    if is_tombstoned(session, content_hash):
        return IngestResult(None, "skipped", "内容已在 PC 删除（墓碑），不再入库")

    # 1) 库内已有相同内容 → 去重（同一物理内容只建一条 Asset）
    existing = _find_existing_asset(session, content_hash, size)
    if existing is not None:
        return IngestResult(existing.id, "duplicate", "内容已存在，跳过")

    info = parse_media(src)
    # v1.14.6 拍摄时间可信度排序：相机文件名内嵌时间（VID_/IMG_YYYYMMDD_HHMMSS，按下快门
    # 那一刻的本地时钟，不怕容器被转码改写）> EXIF/mvhd（可能被转码重写）> 文件 mtime。
    # 上传场景 mtime 是"上传时刻"而非拍摄时刻，会污染时间线，只能最后兜底。
    from .media import captured_at_from_camera_name
    name_dt = captured_at_from_camera_name(src.name)
    if name_dt is not None:
        info.captured_at = name_dt
    elif info.captured_at is None:
        info.captured_at = datetime.fromtimestamp(src.stat().st_mtime)

    # 2) 决定落盘路径（同名智能判重）
    dest, rel, same_as_disk = _dest_path_for(session, src, content_hash, info.captured_at, src.stat().st_mtime)

    if in_place:
        stored_rel = str(src.resolve())
    elif same_as_disk:
        # 磁盘上已有同一文件但库里没索引 → 直接索引现有文件
        stored_rel = rel
    else:
        shutil.copy2(src, dest)
        stored_rel = rel

    # 3) 缩略图 / 封面（rel 仅用于缩略图命名，与实际存储位置解耦）
    real_file = src if (in_place or same_as_disk) else dest
    if info.media_type == "video":
        generate_video_poster(real_file, rel)
        if not in_place:
            # faststart 重排（moov 挪到文件头，纯字节搬运不重编码）：
            # 浏览器/App 不再整段预取。只动 originals 里的副本，用户原文件一律不碰
            try:
                from .video_meta import ensure_faststart
                if ensure_faststart(dest):
                    size = dest.stat().st_size   # 重排后字节数微变，与磁盘保持一致
            except Exception:  # noqa: BLE001 重排失败保留原文件，不影响入库
                pass
    else:
        generate_photo_thumbs(real_file, rel)

    # 4) 地点（离线优先，静默失败）
    place = geocode.reverse(info.gps_lat, info.gps_lon) if info.gps_lat else None

    asset = Asset(
        kind=info.kind,
        media_type=info.media_type,
        original_name=src.name,
        stored_path=stored_rel,
        thumb_rel=rel,
        content_hash=content_hash,
        size=size,
        width=info.width,
        height=info.height,
        orientation=info.orientation,
        duration_s=info.duration_s,
        captured_at=info.captured_at,
        camera_model=info.camera_model,
        gps_lat=info.gps_lat,
        gps_lon=info.gps_lon,
        focal_length=info.focal_length,
        f_number=info.f_number,
        exposure=info.exposure,
        iso=info.iso,
        source=source,
        device_id=device_id,
        import_folder_id=import_folder_id,
    )
    if place:
        asset.place_country = place.get("country")
        asset.place_admin = place.get("admin")
        asset.place_city = place.get("city")
        asset.place_poi = place.get("poi")
    session.add(asset)
    session.flush()

    # 5) 基础标签
    for t in _basic_tags(asset):
        session.add(Tag(asset_id=asset.id, name=t, source="system"))

    return IngestResult(asset.id, "stored")


def _basic_tags(asset: Asset) -> list[str]:
    tags: list[str] = [asset.kind, asset.media_type]
    if asset.media_type == "video":
        tags.append("视频")
    if asset.kind == "screenshot":
        tags.append("截图")
    if asset.camera_model:
        tags.append(f"设备:{asset.camera_model}")
    if asset.place_city:
        tags.append(f"城市:{asset.place_city}")
    return list(dict.fromkeys(tags))
