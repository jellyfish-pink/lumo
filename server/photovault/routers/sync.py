"""同步 API：清单比对 + 上传入库。

协议（v1 骨架）：
1. POST /api/sync/manifest   App 上报文件清单（含 sha256）→ 服务端返回需上传列表
   （哈希已在库 → known；不在 → upload）
2. PUT  /api/sync/upload     单文件上传（流式接收，Header 携带元数据）→ 走入库管线
   断点续传（分块）v1.0 后续迭代，骨架先整文件上传。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..hashing import sha256_file
from ..ingest import ingest_file
from ..models import Asset, Device
from ..security import authenticate_device
from datetime import datetime, timezone

router = APIRouter(prefix="/api/sync", tags=["sync"])

# 同名同拍摄时间的身份匹配窗口（秒）：覆盖 App 端 UTC 时间戳与 EXIF 本地时间的时区差
_MATCH_WINDOW_S = 48 * 3600


def _match_sync_asset(db, name: str, cap_dt: datetime | None) -> Asset | None:
    """按「文件名 + 拍摄时间」在 sync 来源里找同一张照片。

    同名候选唯一 → 直接命中；多个时取拍摄时间最接近的，超出窗口视为不同照片。
    """
    from sqlalchemy import select as _select
    cands = db.execute(
        _select(Asset).where(Asset.original_name == name,
                             Asset.source == "sync", Asset.trashed.is_(False))
    ).scalars().all()
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    if cap_dt is None:
        return None
    def _diff(a: Asset) -> float:
        if a.captured_at is None:
            return float("inf")
        return abs((a.captured_at - cap_dt).total_seconds())
    best = min(cands, key=_diff)
    return best if _diff(best) <= _MATCH_WINDOW_S else None


def _apply_gps(match: Asset, lat: float, lon: float) -> None:
    """写入 GPS 并就地逆地理编码（与 ingest 同一套字段）。"""
    from ..geocode import reverse
    match.gps_lat = lat
    match.gps_lon = lon
    place = reverse(lat, lon)
    if place:
        match.place_country = place.get("country")
        match.place_admin = place.get("admin")
        match.place_city = place.get("city")
        match.place_poi = place.get("poi")


def require_device(x_device_token: str | None = Header(default=None),
                   db: Session = Depends(get_db)) -> Device:
    device = authenticate_device(db, x_device_token)
    if device is None:
        raise HTTPException(401, "设备未配对或令牌无效")
    return device


class ManifestItem(BaseModel):
    path: str          # 设备端相对路径/文件名
    name: str          # 文件名
    size: int
    mtime: int | None = None   # Unix 秒
    sha256: str


class ManifestBody(BaseModel):
    items: list[ManifestItem]


@router.post("/manifest")
def manifest(body: ManifestBody, device: Device = Depends(require_device),
             db: Session = Depends(get_db)) -> dict:
    """三级判定（v1.14）：
    ① 墓碑表命中（PC 上已删除）→ deleted：App 端记录跳过，不再上传
    ② 库内已有相同内容（非回收站）→ known：跳过
    ③ 都没有 → upload
    """
    from ..models import DeletedHash
    from ..trash import is_tombstoned

    upload: list[ManifestItem] = []
    known: list[str] = []
    deleted: list[str] = []
    # 批量预取墓碑，避免逐条 get
    hashes = list({i.sha256 for i in body.items})
    tomb_rows = db.execute(
        select(DeletedHash.content_hash).where(DeletedHash.content_hash.in_(hashes))
    ).scalars().all() if hashes else []
    tombstones = set(tomb_rows)

    for item in body.items:
        if item.sha256 in tombstones or is_tombstoned(db, item.sha256):
            deleted.append(item.sha256)
            continue
        exists = db.execute(
            select(Asset.id).where(Asset.content_hash == item.sha256,
                                   Asset.size == item.size, Asset.trashed.is_(False))
        ).scalar_one_or_none()
        if exists:
            known.append(item.sha256)
        else:
            upload.append(item)
    return {"upload": [i.model_dump() for i in upload], "known": known,
            "deleted": deleted}


@router.put("/upload")
async def upload(file: UploadFile = File(...),
                 x_file_name: str = Header(default="unnamed"),
                 x_file_hash: str = Header(default=""),
                 x_file_size: int = Header(default=0),
                 x_capture_time: int | None = Header(default=None),  # Unix 秒，拍摄时间
                 device: Device = Depends(require_device),
                 db: Session = Depends(get_db)) -> dict:
    """接收 App 上传的媒体文件并入库（流式写临时文件，防止大视频占内存）。"""
    max_size = 20 * 1024**3  # 20GB 上限保护
    with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tmp:
        tmp_path = Path(tmp.name)
        size = 0
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > max_size:
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(413, "文件过大")
            tmp.write(chunk)

    src = tmp_path.with_name(x_file_name or tmp_path.name)
    try:
        if x_file_hash and sha256_file(tmp_path) != x_file_hash:
            raise HTTPException(400, "上传内容哈希不一致，请重传")
        tmp_path.rename(src)

        # v1.14.5 身份合并守卫：App 端拿到照片定位权限后，同一文件的内容字节会
        # 变化（EXIF 里多回 GPS），指纹对不上清单会当成新文件重传 → 整库重复。
        # 这里按「文件名 + 拍摄时间」识别为同一张照片：更新原记录并放弃新文件，
        # 绝不重复入库。GPS 存在于新内容时顺带回填（旧记录多半是被系统抹掉 GPS 的版本）。
        cap_dt = (datetime.fromtimestamp(x_capture_time, tz=timezone.utc).replace(tzinfo=None)
                  if x_capture_time else None)
        match = _match_sync_asset(db, x_file_name, cap_dt) if x_file_name else None
        if match is not None and match.content_hash != x_file_hash:
            from ..media import parse_media
            match.content_hash = x_file_hash
            match.size = size
            try:
                info = parse_media(src)
            except Exception:  # noqa: BLE001
                info = None
            if info is not None:
                if info.captured_at is not None:
                    match.captured_at = info.captured_at
                if info.camera_model and not match.camera_model:
                    match.camera_model = info.camera_model
                if info.width and not match.width:
                    match.width = info.width
                    match.height = info.height
                    match.orientation = info.orientation
                if info.gps_lat is not None and match.gps_lat is None:
                    _apply_gps(match, info.gps_lat, info.gps_lon)
            db.commit()
            device.last_sync_at = datetime.now(timezone.utc)
            return {"status": "merged", "asset_id": match.id,
                    "reason": "同名同拍摄时间已存在，更新指纹/GPS 后合并"}

        result = ingest_file(db, src, source="sync", device_id=device.id)
    finally:
        tmp_path.unlink(missing_ok=True)
        src.unlink(missing_ok=True)

    device.last_sync_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": result.status, "asset_id": result.asset_id, "reason": result.reason}
