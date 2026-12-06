"""WebDAV 兼容层。

目标：让 FolderSync 等第三方 App 在没有装配套 App 时也能同步（大纲 2.1「兼容模式」）。

- 根路径 /dav/ 映射到原片目录（originals），目录结构为 年/月
- Basic 认证：用户名任意（建议 photovault），密码 = Web 管理密码
- PUT：接收文件后自动走入库管线（内容哈希去重 + 年月归档 + EXIF 分类），
  重复上传返回成功但不产生副本
- PROPFIND：Depth 0/1，列目录与文件
- DELETE：路径匹配到已入库资产 → 移入回收站（走统一回收站机制）

实现说明：仅支持 DAV Class 1 所需的最小方法集（无锁），足够 FolderSync/DavDrive 使用。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response, HTTPException

from ..config import settings
from ..db import get_session
from ..hashing import sha256_file
from ..ingest import ingest_file
from ..media import is_photo, is_video
from ..models import Asset
from ..trash import resolve_stored
from sqlalchemy import select

router = APIRouter(prefix="/dav")

ALLOW = "OPTIONS, GET, HEAD, PUT, PROPFIND, MKCOL, DELETE"


def _check_auth(request: Request) -> bool:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        return False
    import base64
    try:
        user, pwd = base64.b64decode(auth[6:]).decode("utf-8").split(":", 1)
    except Exception:  # noqa: BLE001
        return False
    from ..db import SessionLocal
    from .system import verify_admin_password
    db = SessionLocal()
    try:
        return verify_admin_password(db, pwd)
    finally:
        db.close()


def _safe_path(path: str) -> Path:
    """把 URL 路径解析到当前 originals 根内，防目录穿越。"""
    from ..storage import current_root

    root = current_root()
    p = (root / path).resolve()
    if not str(p).startswith(str(root.resolve())):
        raise HTTPException(403, "路径越界")
    return p


def _http_date(ts: float) -> str:
    return format_datetime(datetime.fromtimestamp(ts, tz=timezone.utc), usegmt=True)


def _prop_entry(href: str, name: str, *, is_dir: bool, size: int = 0, mtime: float = 0.0) -> str:
    if is_dir:
        props = ("<D:resourcetype><D:collection/></D:resourcetype>"
                 f"<D:displayname>{escape(name)}</D:displayname>"
                 f"<D:getlastmodified>{_http_date(mtime)}</D:getlastmodified>")
    else:
        ctype = "video/mp4" if Path(name).suffix.lower() in {".mp4", ".mov", ".m4v", ".mkv", ".webm"} \
            else "image/jpeg"
        props = ("<D:resourcetype/>"
                 f"<D:displayname>{escape(name)}</D:displayname>"
                 f"<D:getcontentlength>{size}</D:getcontentlength>"
                 f"<D:getcontenttype>{ctype}</D:getcontenttype>"
                 f"<D:getlastmodified>{_http_date(mtime)}</D:getlastmodified>")
    return (f"<D:response><D:href>{escape(href)}</D:href>"
            f"<D:propstat><D:prop>{props}</D:prop>"
            f"<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")


def _multistatus(entries: list[str]) -> Response:
    xml = ('<?xml version="1.0" encoding="utf-8"?>'
           '<D:multistatus xmlns:D="DAV:">' + "".join(entries) + "</D:multistatus>")
    return Response(content=xml, media_type="application/xml; charset=utf-8", status_code=207)


@router.api_route("/{path:path}", methods=["OPTIONS", "PROPFIND", "GET", "HEAD",
                                            "PUT", "MKCOL", "DELETE"])
async def dav(request: Request, path: str = ""):
    if not _check_auth(request):
        return Response(status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Lumo"'})

    method = request.method.upper()
    from ..storage import current_root
    target = _safe_path(path) if path else current_root()
    depth = request.headers.get("Depth", "1")

    if method == "OPTIONS":
        return Response(status_code=200, headers={"Allow": ALLOW, "DAV": "1, 2"})

    if method == "MKCOL":
        # 存储布局由服务端自动管理（年/月），目录创建直接应答成功
        return Response(status_code=201)

    if method == "PROPFIND":
        if not target.exists():
            raise HTTPException(404, "资源不存在")
        entries = []
        if target.is_dir():
            entries.append(_prop_entry(f"/dav/{path}", target.name or "dav", is_dir=True,
                                       mtime=target.stat().st_mtime))
            if depth in ("1", "infinity"):
                for child in sorted(target.iterdir()):
                    rel = f"{path}/{child.name}".lstrip("/")
                    if child.is_dir():
                        entries.append(_prop_entry(f"/dav/{rel}", child.name, is_dir=True,
                                                   mtime=child.stat().st_mtime))
                    else:
                        st = child.stat()
                        entries.append(_prop_entry(f"/dav/{rel}", child.name,
                                                   is_dir=False, size=st.st_size,
                                                   mtime=st.st_mtime))
        else:
            st = target.stat()
            entries.append(_prop_entry(f"/dav/{path}", target.name, is_dir=False,
                                       size=st.st_size, mtime=st.st_mtime))
        return _multistatus(entries)

    if method in ("GET", "HEAD"):
        if not target.is_file():
            raise HTTPException(404, "资源不存在")
        ctype = "video/mp4" if target.suffix.lower() in {".mp4", ".mov", ".m4v", ".mkv", ".webm"} \
            else "image/jpeg"
        if method == "HEAD":
            return Response(status_code=200, media_type=ctype,
                            headers={"Content-Length": str(target.stat().st_size)})
        return Response(content=target.read_bytes(), media_type=ctype)

    if method == "PUT":
        return await _dav_put(path, request)

    if method == "DELETE":
        return _dav_delete(path, target)

    raise HTTPException(405, "不支持的方法")


async def _dav_put(path: str, request: Request) -> Response:
    """接收文件 → 入库管线（去重 + 年月归档）。返回 Location 指向实际落盘路径。"""
    if not (is_photo(Path(path)) or is_video(Path(path))):
        # 非媒体文件（如 .nomedia/缩略图缓存）直接忽略但应答成功，避免客户端无限重试
        async for _ in request.stream():
            pass
        return Response(status_code=201)

    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(path).suffix or ".bin") as tmp:
        tmp_path = Path(tmp.name)
        try:
            async for chunk in request.stream():
                tmp.write(chunk)
        except Exception:  # noqa: BLE001
            tmp_path.unlink(missing_ok=True)
            raise

    try:
        if not tmp_path.stat().st_size:
            tmp_path.unlink(missing_ok=True)
            raise HTTPException(400, "空文件")
        staged = tmp_path.with_name(Path(path).name or tmp_path.name)
        tmp_path.rename(staged)
        try:
            with get_session() as db:
                result = ingest_file(db, staged, source="sync")
                location = ""
                if result.asset_id:
                    asset = db.get(Asset, result.asset_id)
                    location = asset.stored_path if asset else ""
        finally:
            staged.unlink(missing_ok=True)
        return Response(status_code=201,
                        headers={"Location": f"/dav/{location}".replace("\\", "/")})
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"入库失败: {e}")


def _dav_delete(path: str, target: Path) -> Response:
    """路径对应已入库资产 → 移入回收站；否则拒绝（防误删）。"""
    from ..storage import current_root
    from ..trash import tombstone_hashes

    root = current_root()
    if not path or target == root.resolve():
        raise HTTPException(403, "不允许删除根目录")
    rel = str(target.relative_to(root)) if target.is_relative_to(root) else path
    with get_session() as db:
        asset = db.execute(
            select(Asset).where(Asset.stored_path.in_([rel, str(target)]))
        ).scalars().first()
        if asset is None:
            raise HTTPException(404, "未找到对应的库内文件（服务端不允许直接删除非库内文件）")
        asset.trashed = True
        asset.deleted_at = datetime.now(timezone.utc)
        tombstone_hashes(db, [asset.content_hash],
                         sizes={asset.content_hash: asset.size}, source="trash")
        db.commit()
    return Response(status_code=204)
