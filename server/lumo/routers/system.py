"""系统级 API：健康检查、登录、存储统计。"""
from __future__ import annotations

import hashlib
import secrets as _secrets
import shutil
import sys

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from .. import __version__
from ..config import settings
from ..db import get_db
from ..models import Asset
from ..autoscan import get_setting, set_setting

router = APIRouter(prefix="/api/system", tags=["system"])

_KEY_ADMIN_HASH = "admin_password_hash"
_KEY_ADMIN_SALT = "admin_password_salt"


def _hash_pw(salt: str, password: str) -> str:
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def admin_password_custom(db: Session) -> bool:
    """是否已在设置中自定义登录密码（否则用 config/.env 默认值）。"""
    return get_setting(db, _KEY_ADMIN_HASH) is not None


def verify_admin_password(db: Session, password: str) -> bool:
    """登录密码校验：优先设置表里的自定义密码，回落到 config 默认值。"""
    stored = get_setting(db, _KEY_ADMIN_HASH)
    if stored is not None:
        salt = get_setting(db, _KEY_ADMIN_SALT) or ""
        return _secrets.compare_digest(stored, _hash_pw(salt, password))
    return _secrets.compare_digest(settings.admin_password, password)


def set_admin_password(db: Session, password: str) -> None:
    salt = _secrets.token_hex(8)
    set_setting(db, _KEY_ADMIN_SALT, salt)
    set_setting(db, _KEY_ADMIN_HASH, _hash_pw(salt, password))


@router.get("/health")
def health() -> dict:
    out = {"status": "ok", "app": "Lumo", "version": __version__}
    try:   # 模型自动下载进度（开源发行版首次启动时可见）
        from ..model_dl import status as _mdl_status
        out["models"] = _mdl_status()
    except Exception:  # noqa: BLE001
        pass
    return out


class LoginBody(BaseModel):
    password: str


@router.post("/login")
def login(body: LoginBody, db: Session = Depends(get_db)) -> dict:
    """v1 简单口令登录，返回 session token（内存态，重启失效）。"""
    if not verify_admin_password(db, body.password):
        raise HTTPException(401, "密码错误")
    token = _secrets.token_hex(16)
    _SESSION_TOKENS.add(token)
    return {"token": token, "expires_hint": "服务重启后失效（v1 简化实现）"}


_SESSION_TOKENS: set[str] = set()


def require_session(authorization: str | None = Header(default=None)) -> None:
    """Web 界面鉴权依赖（Authorization: Bearer <token>）。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "未登录")
    if authorization[7:] not in _SESSION_TOKENS:
        raise HTTPException(401, "登录已过期")


def require_viewer(authorization: str | None = Header(default=None),
                   x_device_token: str | None = Header(default=None),
                   db: Session = Depends(get_db)) -> None:
    """只读图库鉴权：Web 会话 或 已配对设备令牌任一通过即可（手机 App 浏览用）。"""
    if authorization and authorization.startswith("Bearer ") \
            and authorization[7:] in _SESSION_TOKENS:
        return
    from ..security import authenticate_device
    if x_device_token and authenticate_device(db, x_device_token) is not None:
        return
    raise HTTPException(401, "未登录")


class AdminPasswordBody(BaseModel):
    old_password: str
    new_password: str


@router.post("/admin-password")
def set_admin_password_api(body: AdminPasswordBody, db: Session = Depends(get_db),
                           _: None = Depends(require_session)) -> dict:
    """修改登录密码（网页管理员操作，需验证原密码）。"""
    if not verify_admin_password(db, body.old_password):
        raise HTTPException(401, "原密码错误")
    if len(body.new_password) < 4:
        raise HTTPException(400, "新密码至少 4 位")
    set_admin_password(db, body.new_password)
    return {"status": "ok", "login_password_custom": True}


@router.get("/stats")
def stats(db: Session = Depends(get_db)) -> dict:
    total_assets = db.scalar(select(func.count(Asset.id)).where(Asset.trashed.is_(False))) or 0
    photos = db.scalar(select(func.count(Asset.id)).where(Asset.media_type == "photo", Asset.trashed.is_(False))) or 0
    videos = db.scalar(select(func.count(Asset.id)).where(Asset.media_type == "video", Asset.trashed.is_(False))) or 0
    total_size = db.scalar(select(func.coalesce(func.sum(Asset.size), 0)).where(Asset.trashed.is_(False))) or 0
    usage = shutil.disk_usage(settings.data_dir)
    return {
        "total_assets": total_assets,
        "photos": photos,
        "videos": videos,
        "total_size_bytes": int(total_size),
        "disk_free_bytes": usage.free,
        "disk_total_bytes": usage.total,
    }


# ---------- 设备管理 ----------

@router.get("/devices")
def devices(db: Session = Depends(get_db), _: None = Depends(require_session)) -> list[dict]:
    from ..models import Device
    rows = db.execute(select(Device).order_by(Device.paired_at.desc())).scalars().all()
    return [{
        "id": d.id, "name": d.name, "platform": d.platform,
        "paired_at": d.paired_at.isoformat(),
        "last_sync_at": d.last_sync_at.isoformat() if d.last_sync_at else None,
        "revoked": d.revoked,
    } for d in rows]


@router.post("/devices/{device_id}/revoke")
def revoke_device(device_id: str, db: Session = Depends(get_db),
                  _: None = Depends(require_session)) -> dict:
    from ..models import Device
    d = db.get(Device, device_id)
    if d is None:
        raise HTTPException(404, "设备不存在")
    d.revoked = True
    db.commit()
    return {"status": "revoked", "id": device_id}


# ---------- 系统设置（导入文件夹定时扫描等） ----------

@router.get("/settings")
def get_settings(db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    from ..autoscan import read_config
    from ..ai import CLUSTER_THRESHOLD
    from ..ai_index import _get_min_photos, get_setting as _gs
    cfg = read_config(db)
    saved = _gs(db, "cluster_threshold")
    saved_limit = _gs(db, "ai_search_limit")
    from .. import autostart
    from ..privacy import is_enabled as _privacy_on
    from ..storage import status as _storage_status
    return {"auto_scan_enabled": cfg["enabled"],
            "auto_scan_interval_min": cfg["interval_min"],
            "auto_scan_last": cfg["last"] or None,
            "cluster_threshold": float(saved) if saved else CLUSTER_THRESHOLD,
            "min_person_photos": _get_min_photos(db),
            "ai_search_limit": int(saved_limit) if saved_limit else 24,
            "autostart_enabled": autostart.is_enabled(),
            "autostart_available": sys.platform == "win32",
            "privacy_protected": _privacy_on(db),
            "login_password_custom": admin_password_custom(db),
            "storage": _storage_status()}


class SettingsBody(BaseModel):
    auto_scan_enabled: bool | None = None
    auto_scan_interval_min: int | None = None
    cluster_threshold: float | None = None
    min_person_photos: int | None = None
    ai_search_limit: int | None = None
    autostart_enabled: bool | None = None
    originals_root: str | None = None   # 备份存储位置；空串=恢复默认 data/originals


@router.put("/settings")
def put_settings(body: SettingsBody, db: Session = Depends(get_db),
                 _: None = Depends(require_session)) -> dict:
    from ..autoscan import (MAX_INTERVAL_MIN, MIN_INTERVAL_MIN, read_config,
                            set_setting)
    from ..ai import set_cluster_threshold
    from ..ai_index import _get_min_photos, get_setting as _gs

    old_th = _gs(db, "cluster_threshold")
    old_min = _gs(db, "min_person_photos")

    if body.auto_scan_enabled is not None:
        set_setting(db, "auto_scan_enabled", "1" if body.auto_scan_enabled else "0")
    if body.auto_scan_interval_min is not None:
        iv = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, body.auto_scan_interval_min))
        set_setting(db, "auto_scan_interval_min", str(iv))
    if body.cluster_threshold is not None:
        from .. import ai as _ai
        set_cluster_threshold(body.cluster_threshold)   # clamp 后立即生效
        set_setting(db, "cluster_threshold", str(_ai.CLUSTER_THRESHOLD))
    if body.min_person_photos is not None:
        set_setting(db, "min_person_photos", str(max(1, min(100, int(body.min_person_photos)))))
    if body.ai_search_limit is not None:
        set_setting(db, "ai_search_limit", str(max(4, min(200, int(body.ai_search_limit)))))

    storage_error: str | None = None
    if body.originals_root is not None:
        raw = body.originals_root.strip()
        if not raw:
            # 恢复默认位置
            from ..storage import set_custom_root
            set_custom_root(db, None)
        else:
            try:
                from pathlib import Path as _P
                p = _P(raw)
                if not p.is_absolute():
                    raise ValueError("必须是绝对路径（如 D:\\Photos）")
                # 允许不存在（自动创建），但父目录必须存在，防手滑输错盘符
                probe = p if p.exists() else p.parent
                if not probe.exists():
                    raise ValueError("目录不存在且无法创建（请检查盘符/父目录）")
                from ..storage import set_custom_root
                set_custom_root(db, str(p))
                db.commit()
            except (ValueError, OSError) as e:
                storage_error = str(e)

    autostart_changed = False
    if body.autostart_enabled is not None and sys.platform == "win32":
        from .. import autostart
        if body.autostart_enabled and not autostart.is_enabled():
            autostart.enable()
            autostart_changed = True
        elif not body.autostart_enabled and autostart.is_enabled():
            autostart.disable()
            autostart_changed = True

    # 聚类阈值或最少照片数真的变了 → 后台自动重新聚类（人物列表随之更新）
    new_th = _gs(db, "cluster_threshold")
    new_min = _gs(db, "min_person_photos")
    recluster_started = False
    if new_th != old_th or new_min != old_min:
        from ..ai_index import start_recluster_async
        recluster_started = start_recluster_async()

    cfg = read_config(db)
    from ..ai import CLUSTER_THRESHOLD
    from .. import autostart
    from ..storage import status as _storage_status
    saved_limit = _gs(db, "ai_search_limit")
    return {"auto_scan_enabled": cfg["enabled"],
            "auto_scan_interval_min": cfg["interval_min"],
            "auto_scan_last": cfg["last"] or None,
            "cluster_threshold": CLUSTER_THRESHOLD,
            "min_person_photos": _get_min_photos(db),
            "ai_search_limit": int(saved_limit) if saved_limit else 24,
            "autostart_enabled": autostart.is_enabled(),
            "recluster_started": recluster_started,
            "storage": _storage_status(),
            "storage_error": storage_error}


# ---------- 隐私空间（隐藏照片/人物的密码保护） ----------

class PrivacyPasswordBody(BaseModel):
    password: str
    old_password: str | None = None   # 已设密码时修改需带旧密码确认


@router.post("/privacy-password")
def set_privacy_password(body: PrivacyPasswordBody, db: Session = Depends(get_db),
                         _: None = Depends(require_session)) -> dict:
    """设置/修改隐私空间密码（网页管理员操作）。"""
    from .. import privacy
    if privacy.is_enabled(db):
        if not body.old_password or not privacy.verify(db, body.old_password):
            raise HTTPException(401, "原隐私密码错误")
    if len(body.password) < 4:
        raise HTTPException(400, "密码至少 4 位")
    privacy.set_password(db, body.password)
    return {"status": "ok", "privacy_protected": True}


@router.get("/privacy-status")
def privacy_status(db: Session = Depends(get_db),
                   _: None = Depends(require_viewer)) -> dict:
    """隐私空间是否已设密码（Web 会话或设备令牌均可查询）。"""
    from .. import privacy
    return {"privacy_protected": privacy.is_enabled(db)}


class PrivacyUnlockBody(BaseModel):
    password: str


@router.post("/privacy/unlock")
def privacy_unlock(body: PrivacyUnlockBody, db: Session = Depends(get_db),
                   _: None = Depends(require_viewer)) -> dict:
    """验证隐私密码，签发 30 分钟解锁令牌（Web/App 通用）。"""
    from .. import privacy
    if not privacy.is_enabled(db):
        # 未启用保护：视为直接放行（前端引导先设置密码）
        return {"unlocked": True, "privacy_protected": False, "token": None}
    if not privacy.verify(db, body.password):
        raise HTTPException(401, "隐私密码错误")
    return {"unlocked": True, "privacy_protected": True, "token": privacy.issue_token()}
