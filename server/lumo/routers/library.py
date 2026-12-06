"""图库 API：时间线、相册、收藏/隐藏、地点、搜索、缩略图/原文件、导出。"""
from __future__ import annotations

import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete, func as sa_func
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import Select

from ..config import settings
from ..db import get_db
from ..media import parse_photo
from ..models import Album, AlbumItem, Asset, ImportFolder
from .system import require_session, require_viewer

router = APIRouter(prefix="/api/library", tags=["library"])

PAGE_SIZE = 60


# ---------- 查询辅助 ----------

def _base_query(*, month: str | None = None, media_type: str | None = None,
                city: str | None = None, admin: str | None = None,
                country: str | None = None,
                camera: str | None = None,
                favorite: bool | None = None, hidden: bool = False,
                q: str | None = None) -> select:
    stmt = select(Asset).where(Asset.trashed.is_(False), Asset.hidden.is_(hidden),
                               Asset.kind != "other")
    if month:
        stmt = stmt.where(sa_func.strftime("%Y-%m", Asset.captured_at) == month)
    if media_type:
        stmt = stmt.where(Asset.media_type == media_type)
    if city:
        stmt = stmt.where(Asset.place_city == city)
    if admin:
        # 上一级区划筛选：区划名 / 去掉「市」后缀的城市名 都算
        no_suffix = admin[:-1] if admin.endswith("市") and len(admin) > 2 else admin
        stmt = stmt.where(or_(Asset.place_admin == admin,
                              Asset.place_city == admin,
                              Asset.place_city == no_suffix))
    if country:
        stmt = stmt.where(Asset.place_country == country)
    if camera:
        stmt = stmt.where(Asset.camera_model == camera)
    if favorite is not None:
        stmt = stmt.where(Asset.favorite.is_(favorite))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(
            Asset.original_name.like(like),
            Asset.place_city.like(like),
            Asset.place_poi.like(like),
            Asset.camera_model.like(like),
        ))
    return stmt


def _query_page(stmt: select, cursor: str | None, db: Session) -> dict:
    if cursor:
        # 键集分页：cursor 形如 "captured_at|id"（旧版纯时间戳格式仍兼容）。
        # 严格小于 (captured_at, id) 保证同一秒的连拍在翻页边界不丢不重。
        try:
            if "|" in cursor:
                cur_iso, cur_id = cursor.rsplit("|", 1)
                if cur_iso == "null":
                    # 已进入无时间戳区段：只取更靠后的无时间戳行
                    stmt = stmt.where(and_(Asset.captured_at.is_(None),
                                           Asset.id < cur_id))
                else:
                    cur = datetime.fromisoformat(cur_iso)
                    stmt = stmt.where(or_(
                        Asset.captured_at < cur,
                        and_(Asset.captured_at == cur, Asset.id < cur_id),
                        Asset.captured_at.is_(None),   # 无时间戳的照片固定排在最后
                    ))
            else:
                cur = datetime.fromisoformat(cursor)
                stmt = stmt.where(Asset.captured_at < cur)
        except ValueError:
            raise HTTPException(400, "cursor 格式错误")
    stmt = stmt.order_by(Asset.captured_at.desc(), Asset.id.desc()).limit(PAGE_SIZE + 1)
    rows = db.execute(stmt).scalars().all()
    has_more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    if has_more and rows:
        last = rows[-1]
        next_cursor = f"{last.captured_at.isoformat()}|{last.id}" if last.captured_at else f"null|{last.id}"
    else:
        next_cursor = None
    return {"items": [_asset_dto(a) for a in rows], "next_cursor": next_cursor, "has_more": has_more}


# ---------- 时间线 / 搜索 ----------

@router.get("/timeline")
def timeline(cursor: str | None = None, month: str | None = None,
             media_type: str | None = None, city: str | None = None,
             admin: str | None = None, country: str | None = None,
             camera: str | None = None, favorite: bool | None = None,
             hidden: bool = False, q: str | None = None,
             x_unlock_token: str | None = Header(default=None),
             db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """照片墙主查询：时间线/收藏/隐藏/搜索/地点筛选，游标分页。"""
    if hidden:   # 隐藏照片读取 = 隐私空间内容，密码启用后需解锁令牌
        from ..privacy import require_unlock
        require_unlock(db, x_unlock_token)
    stmt = _base_query(month=month, media_type=media_type, city=city, admin=admin,
                       country=country, camera=camera, favorite=favorite,
                       hidden=hidden, q=q)
    return _query_page(stmt, cursor, db)


@router.get("/months")
def months(media_type: str | None = None, db: Session = Depends(get_db),
           _: None = Depends(require_viewer)) -> list[dict]:
    """按月聚合数量（时间线月份选择面板用）。

    media_type 传入时数量随类型筛选联动（与 App 端时间线/视频页一致），
    避免出现「显示 221 张点进去是空的」的数量误导。
    """
    stmt = (select(sa_func.strftime("%Y-%m", Asset.captured_at).label("m"),
                   sa_func.count(Asset.id).label("c"))
            .where(Asset.trashed.is_(False), Asset.hidden.is_(False),
                   Asset.kind != "other"))
    if media_type:
        stmt = stmt.where(Asset.media_type == media_type)
    rows = db.execute(stmt.group_by("m")
                      .order_by(sa_func.strftime("%Y-%m", Asset.captured_at).desc())).all()
    return [{"month": m, "count": c} for m, c in rows if m]


@router.get("/places")
def places(db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> list[dict]:
    """按城市聚合（地点分类入口）。country/admin = 国家 / 上一级区划显示名。

    同一城市名可能因新旧标注并存返回多行（admin 不同），这里按（国家+城市）
    合并为一行：计数累加，admin 取非空众数，保证前端列表键唯一。"""
    rows = db.execute(
        select(Asset.place_country, Asset.place_city, Asset.place_admin,
               sa_func.count(Asset.id))
        .where(Asset.trashed.is_(False), Asset.hidden.is_(False),
               Asset.place_city.is_not(None), Asset.kind != "other")
        .group_by(Asset.place_country, Asset.place_city, Asset.place_admin)
        .order_by(sa_func.count(Asset.id).desc())
    ).all()
    merged: dict[tuple, dict] = {}
    for c, c2, a, n in rows:
        key = (c, c2)
        if key not in merged:
            merged[key] = {"country": c, "city": c2, "admin": a,
                           "count": 0, "_admin_counts": {}}
        m = merged[key]
        m["count"] += n
        if a:
            m["_admin_counts"][a] = m["_admin_counts"].get(a, 0) + n
    out = []
    for m in merged.values():
        admins = m.pop("_admin_counts")
        if not m["admin"]:
            # 本行 admin 为空 → 继承该城市其他行的非空众数（如济宁 None 775 张 + 济宁市 683 张）
            m["admin"] = max(admins, key=admins.get) if admins else None
        out.append(m)
    out.sort(key=lambda d: -d["count"])
    return out


class PlaceRenameBody(BaseModel):
    from_city: str
    to_city: str = ""


@router.post("/places/rename")
def rename_place(body: PlaceRenameBody, db: Session = Depends(get_db),
                 _: None = Depends(require_session)) -> dict:
    """地点改名/合并/清除。

    - to_city 非空：该组全部照片改标为 to_city（与已有城市同名即自然合并）
    - to_city 为空：清除该组照片的地点标注（用于手机基站定位写错坐标的补救）
    """
    src = body.from_city.strip()
    dst = body.to_city.strip()
    if not src:
        raise HTTPException(400, "缺少 from_city")
    stmt = select(Asset).where(Asset.place_city == src)
    rows = db.execute(stmt).scalars().all()
    if not rows:
        raise HTTPException(404, "没有使用此地点名的照片")
    if dst:
        # 目标城市已有标注 → 继承它最常见的上一级区划和国家，保证合并后层级一致
        import collections
        admin_counts = collections.Counter(
            a[0] for a in db.execute(
                select(Asset.place_admin).where(Asset.place_city == dst,
                                                Asset.place_admin.is_not(None))
            ).all())
        inherit_admin = admin_counts.most_common(1)[0][0] if admin_counts else None
        country_counts = collections.Counter(
            a[0] for a in db.execute(
                select(Asset.place_country).where(Asset.place_city == dst,
                                                  Asset.place_country.is_not(None))
            ).all())
        inherit_country = country_counts.most_common(1)[0][0] if country_counts else None
    for a in rows:
        a.place_manual = True   # 手动修正过的标注，城市库升级自动刷新时不再覆盖
        if dst:
            a.place_city = dst
            a.place_admin = inherit_admin
            a.place_country = inherit_country
        else:
            a.place_city = None
            a.place_admin = None
            a.place_country = None
    db.commit()
    return {"updated": len(rows), "city": dst or None}


@router.get("/cameras")
def cameras(db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> list[dict]:
    rows = db.execute(
        select(Asset.camera_model, sa_func.count(Asset.id))
        .where(Asset.trashed.is_(False), Asset.hidden.is_(False), Asset.camera_model.is_not(None))
        .group_by(Asset.camera_model).order_by(sa_func.count(Asset.id).desc())
    ).all()
    return [{"camera": c, "count": n} for c, n in rows]


# ---------- 相册管理 ----------

# 「收藏」作为系统内置相册：固定虚拟 id，底层数据仍是 Asset.favorite 标记，
# 不落库、不出现在 Album 表里。对它的加入/移除映射为收藏标记切换，
# 这样收藏与相册在所有客户端统一为一个概念，且老数据无需迁移。
FAV_ALBUM_ID = "__favorites__"


def _fav_assets_stmt() -> Select:
    return select(Asset).where(Asset.favorite.is_(True), Asset.trashed.is_(False),
                               Asset.hidden.is_(False))


@router.get("/albums")
def list_albums(db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> list[dict]:
    # 收藏固定排在第一位
    fav_count = db.scalar(select(sa_func.count(Asset.id)).where(
        Asset.favorite.is_(True), Asset.trashed.is_(False))) or 0
    fav_cover = db.execute(_fav_assets_stmt().with_only_columns(Asset.id).order_by(
        Asset.captured_at.desc().nullslast()).limit(1)).scalar_one_or_none()
    result = [{"id": FAV_ALBUM_ID, "name": "收藏", "type": "favorites",
               "count": fav_count, "cover_id": fav_cover}]
    rows = db.execute(select(Album).order_by(Album.created_at.desc())).scalars().all()
    for a in rows:
        count = db.scalar(select(sa_func.count(AlbumItem.asset_id)).where(AlbumItem.album_id == a.id)) or 0
        cover = db.execute(
            select(Asset.id).join(AlbumItem, AlbumItem.asset_id == Asset.id)
            .where(AlbumItem.album_id == a.id, Asset.trashed.is_(False))
            .order_by(Asset.captured_at.desc().nullslast()).limit(1)
        ).scalar_one_or_none()
        result.append({"id": a.id, "name": a.name, "type": a.type, "count": count, "cover_id": cover})
    return result


class AlbumBody(BaseModel):
    name: str


@router.post("/albums")
def create_album(body: AlbumBody, db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    if not body.name.strip():
        raise HTTPException(400, "相册名不能为空")
    album = Album(name=body.name.strip(), type="manual")
    db.add(album)
    db.commit()
    return {"id": album.id, "name": album.name}


@router.delete("/albums/{album_id}")
def delete_album(album_id: str, db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    if album_id == FAV_ALBUM_ID:
        raise HTTPException(400, "收藏是内置相册，不能删除")
    album = db.get(Album, album_id)
    if album is None:
        raise HTTPException(404, "相册不存在")
    db.execute(sa_delete(AlbumItem).where(AlbumItem.album_id == album_id))
    db.delete(album)
    db.commit()
    return {"status": "deleted"}


@router.get("/albums/{album_id}/assets")
def album_assets(album_id: str, cursor: str | None = None,
                 db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    if album_id == FAV_ALBUM_ID:
        stmt: Select = _fav_assets_stmt()
    else:
        stmt = select(Asset).join(AlbumItem, AlbumItem.asset_id == Asset.id).where(
            AlbumItem.album_id == album_id, Asset.trashed.is_(False),
            Asset.hidden.is_(False))   # 隐藏照片不进相册视图（管理走「隐藏」菜单）
    return _query_page(stmt, cursor, db)


class AlbumAddBody(BaseModel):
    asset_id: str


@router.post("/albums/{album_id}/assets")
def add_to_album(album_id: str, body: AlbumAddBody,
                 db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    if album_id == FAV_ALBUM_ID:   # 加入收藏 = 收藏标记
        asset = db.get(Asset, body.asset_id)
        if asset is None:
            raise HTTPException(404, "资产不存在")
        asset.favorite = True
        db.commit()
        return {"status": "added"}
    if db.get(Album, album_id) is None:
        raise HTTPException(404, "相册不存在")
    if db.get(Asset, body.asset_id) is None:
        raise HTTPException(404, "资产不存在")
    exists = db.execute(select(AlbumItem).where(
        AlbumItem.album_id == album_id, AlbumItem.asset_id == body.asset_id)).scalar_one_or_none()
    if exists is None:
        db.add(AlbumItem(album_id=album_id, asset_id=body.asset_id))
        db.commit()
    return {"status": "added"}


@router.delete("/albums/{album_id}/assets/{asset_id}")
def remove_from_album(album_id: str, asset_id: str,
                      db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    if album_id == FAV_ALBUM_ID:   # 从收藏移除 = 取消收藏
        asset = db.get(Asset, asset_id)
        if asset is not None:
            asset.favorite = False
            db.commit()
        return {"status": "removed"}
    item = db.execute(select(AlbumItem).where(
        AlbumItem.album_id == album_id, AlbumItem.asset_id == asset_id)).scalar_one_or_none()
    if item is not None:
        db.delete(item)
        db.commit()
    return {"status": "removed"}


# ---------- 回收站 ----------

@router.post("/assets/{asset_id}/restore")
def restore(asset_id: str, db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """从回收站恢复（Web 会话或已配对设备均可）。"""
    asset = db.get(Asset, asset_id)
    if asset is None or not asset.trashed:
        raise HTTPException(404, "不在回收站中")
    asset.trashed = False
    asset.deleted_at = None
    from ..trash import untombstone_hashes
    untombstone_hashes(db, [asset.content_hash])   # 撤销墓碑：恢复放行，下次备份可重新入库
    db.commit()
    return {"status": "restored", "id": asset_id}


@router.post("/assets/{asset_id}/purge")
def purge(asset_id: str, db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    """彻底删除 = 只清除索引与缩略图缓存，磁盘文件保留，不可恢复。"""
    from ..trash import _delete_cruft, tombstone_hashes
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "资产不存在")
    if not asset.trashed:
        raise HTTPException(400, "请先移入回收站再彻底删除")
    tombstone_hashes(db, [asset.content_hash], sizes={asset.content_hash: asset.size},
                     source="purge")   # 老版本删除的没打过碑，这里补齐（幂等）
    _delete_cruft(asset)
    _delete_asset_row(db, asset)
    db.commit()
    return {"status": "purged", "id": asset_id}


@router.post("/trash/empty")
def empty_trash(db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    """清空回收站 = 清除全部回收站索引与缩略图缓存，磁盘文件保留。"""
    from ..trash import _delete_cruft, tombstone_hashes
    rows = db.execute(select(Asset).where(Asset.trashed.is_(True))).scalars().all()
    sizes = {a.content_hash: a.size for a in rows}
    tombstone_hashes(db, list(sizes), sizes=sizes, source="purge")   # 幂等补齐
    for asset in rows:
        _delete_cruft(asset)
        _delete_asset_row(db, asset)
    db.commit()
    return {"status": "emptied", "count": len(rows)}


def _delete_asset_row(db: Session, asset: Asset) -> None:
    """删除资产行及其关联（相册项、标签），不动任何文件。"""
    db.execute(sa_delete(AlbumItem).where(AlbumItem.asset_id == asset.id))
    from ..models import Tag
    db.execute(sa_delete(Tag).where(Tag.asset_id == asset.id))
    db.delete(asset)


@router.post("/assets/{asset_id}/delete-file")
def delete_file(asset_id: str, db: Session = Depends(get_db),
                _: None = Depends(require_session)) -> dict:
    """真删文件：把磁盘上的原文件移入 Windows 系统回收站，并删除索引记录。

    UNC 网络路径（NAS）不支持系统回收站，会被直接永久删除——前端已提示。
    """
    import sys
    from ..trash import _delete_cruft, recycle_file
    asset = _get_asset(db, asset_id)
    p = _abs_stored(asset)
    if not p.exists():
        raise HTTPException(404, "原文件不存在")
    if sys.platform != "win32":
        raise HTTPException(500, "仅支持 Windows")
    # 若有客户端（网页/App/其他标签页）正在流式播放该视频，先掐断释放句柄
    from ..streams import cancel_active
    import time
    if cancel_active(asset.id):
        time.sleep(0.5)   # 给事件循环一点时间让 FileResponse 关闭文件句柄
    try:
        recycle_file(str(p))
    except OSError as e:
        if "错误码 32" in str(e):
            raise HTTPException(
                409, "文件正被其他程序占用（可能有设备在播放，或杀毒软件扫描中），请稍后再试")
        raise HTTPException(500, str(e))
    from ..trash import _delete_cruft, tombstone_hashes
    tombstone_hashes(db, [asset.content_hash], sizes={asset.content_hash: asset.size},
                     source="file_delete")
    _delete_cruft(asset)
    _delete_asset_row(db, asset)
    db.commit()
    return {"status": "file_deleted", "id": asset_id}


@router.get("/trash")
def trash_list(cursor: str | None = None,
               db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    """回收站内容（含自动清理倒计时信息）。"""
    stmt = select(Asset).where(Asset.trashed.is_(True)).order_by(Asset.deleted_at.desc())
    if cursor:
        try:
            cur = datetime.fromisoformat(cursor)
            stmt = stmt.where(Asset.deleted_at < cur)
        except ValueError:
            raise HTTPException(400, "cursor 格式错误")
    rows = db.execute(stmt.limit(PAGE_SIZE)).scalars().all()
    return {"items": [_asset_dto(a) for a in rows]}


# ---------- 资产操作：收藏 / 隐藏 ----------

class FlagBody(BaseModel):
    value: bool


def _set_flag(db: Session, asset_id: str, field_name: str, value: bool) -> dict:
    asset = _get_asset(db, asset_id)
    setattr(asset, field_name, value)
    db.commit()
    return {"id": asset.id, field_name: value}


@router.delete("/assets/{asset_id}")
def trash_asset(asset_id: str, db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """删除索引 → 移入回收站（软删除：只移除库索引，PC 磁盘文件不动，{trash_days} 天后自动清索引）。"""
    asset = _get_asset(db, asset_id)
    asset.trashed = True
    asset.deleted_at = datetime.now(timezone.utc)
    from ..trash import tombstone_hashes
    # 进回收站即打墓碑（用户拍板）：PC 不要了 → 手机下次备份不再上传；还原时撤碑
    tombstone_hashes(db, [asset.content_hash], sizes={asset.content_hash: asset.size},
                     source="trash")
    db.commit()
    return {"status": "trashed", "id": asset_id,
            "purge_after_days": settings.trash_days}


@router.post("/assets/{asset_id}/favorite")
def favorite(asset_id: str, body: FlagBody,
             db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """收藏切换（Web 会话或已配对设备均可，App 端收藏用）。"""
    return _set_flag(db, asset_id, "favorite", body.value)


@router.get("/assets/{asset_id}/albums")
def asset_albums(asset_id: str, db: Session = Depends(get_db),
                 _: None = Depends(require_viewer)) -> list[dict]:
    """该照片所属的全部相册（收藏相册排在第一，供加入相册对话框打勾显示）。"""
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "资产不存在")
    out = []
    if asset.favorite and not asset.trashed:
        out.append({"id": FAV_ALBUM_ID, "name": "收藏", "type": "favorites"})
    rows = db.execute(
        select(Album).join(AlbumItem, AlbumItem.album_id == Album.id)
        .where(AlbumItem.asset_id == asset_id).order_by(Album.created_at.desc())
    ).scalars().all()
    for a in rows:
        out.append({"id": a.id, "name": a.name, "type": a.type})
    return out


@router.post("/assets/{asset_id}/hide")
def hide(asset_id: str, body: FlagBody,
         x_unlock_token: str | None = Header(default=None),
         db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """隐藏/取消隐藏照片。设备令牌 + 隐私解锁令牌双重校验（App/网页通用）。"""
    from ..privacy import require_unlock
    require_unlock(db, x_unlock_token)
    return _set_flag(db, asset_id, "hidden", body.value)


@router.get("/assets/{asset_id}")
def asset_detail(asset_id: str, db: Session = Depends(get_db),
                 _: None = Depends(require_viewer)) -> dict:
    """EXIF 详情面板数据（回收站资产也允许）。

    旧资产入库时未提取焦距/光圈/快门/ISO 的，此处实时解析文件补一次并写回。
    """
    a = _get_any_asset(db, asset_id)
    if a.media_type == "photo" and (a.focal_length is None and a.f_number is None
                                    and a.exposure is None and a.iso is None):
        p = _abs_stored(a)
        try:
            if p.exists():
                info = parse_photo(p)
                changed = False
                for field, val in (("focal_length", info.focal_length),
                                   ("f_number", info.f_number),
                                   ("exposure", info.exposure),
                                   ("iso", info.iso)):
                    if val is not None and getattr(a, field) is None:
                        setattr(a, field, val)
                        changed = True
                if changed:
                    db.commit()
        except Exception:  # noqa: BLE001  文件不可达/解析失败不影响详情返回
            pass
    return _asset_dto(a)


# ---------- 导出 ----------

@router.get("/export")
def export(asset_ids: str = "", album_id: str = "",
           db: Session = Depends(get_db), _: None = Depends(require_session)) -> FileResponse:
    """按资产 ID 列表或相册导出 zip（原文件打包）。"""
    if album_id:
        if album_id == FAV_ALBUM_ID:
            rows = db.execute(_fav_assets_stmt().order_by(
                Asset.captured_at.desc().nullslast())).scalars().all()
            name = "收藏"
        else:
            album = db.get(Album, album_id)
            if album is None:
                raise HTTPException(404, "相册不存在")
            rows = db.execute(
                select(Asset).join(AlbumItem, AlbumItem.asset_id == Asset.id)
                .where(AlbumItem.album_id == album_id, Asset.trashed.is_(False))
                .order_by(Asset.captured_at.desc().nullslast())
            ).scalars().all()
            name = album.name
    elif asset_ids:
        ids = [a for a in asset_ids.split(",") if a][:2000]
        rows = db.execute(select(Asset).where(Asset.id.in_(ids))).scalars().all()
        name = "lumo_export"
    else:
        raise HTTPException(400, "需要 asset_ids 或 album_id")

    if not rows:
        raise HTTPException(404, "没有可导出的文件")

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_STORED) as zf:
        for asset in rows:
            p = Path(asset.stored_path)
            if not p.is_absolute():
                from ..storage import resolve_stored
                p = resolve_stored(asset.stored_path)
            if p.exists():
                arc = (f"{asset.captured_at.strftime('%Y%m%d_%H%M%S') if asset.captured_at else asset.id}"
                       f"_{asset.original_name}")
                zf.write(p, arc)

    from starlette.background import BackgroundTask
    return FileResponse(tmp.name, media_type="application/zip",
                        filename=f"{name}.zip",
                        background=BackgroundTask(lambda: os.unlink(tmp.name)))


# ---------- 文件服务 ----------

@router.get("/assets/{asset_id}/thumbnail")
def thumbnail(asset_id: str, size: str = "small", db: Session = Depends(get_db)) -> Response:
    asset = _get_any_asset(db, asset_id)   # 回收站中的照片也允许看缩略图
    size_px = settings.thumb_small if size == "small" else settings.thumb_large
    if asset.thumb_rel:
        from ..thumbnails import thumb_path_for
        p = thumb_path_for(asset.thumb_rel, size_px)
        if p.exists():
            return Response(content=p.read_bytes(), media_type="image/jpeg")
    if asset.media_type == "video":
        # 缩略图缺失（如导入时无 ffmpeg 未抽到封面帧）：现场补抽一次并写盘缓存，
        # 仍失败则返回占位图（深灰底 + ▶），保证前端不出现空白格子。
        from ..thumbnails import thumb_path_for, generate_video_poster, video_placeholder
        rel = asset.thumb_rel or f"_posters/{asset.id}.mp4"
        src = _abs_stored(asset)
        if src.exists():
            try:
                generate_video_poster(src, rel)
            except Exception:  # noqa: BLE001
                pass
        p = thumb_path_for(rel, size_px)
        if p.exists():
            return Response(content=p.read_bytes(), media_type="image/jpeg")
        ph = video_placeholder(size_px)
        return Response(content=ph.read_bytes(), media_type="image/jpeg")
    # 照片缩略图缺失（历史遗留：生成时 HEIC 解码失败/进程中断未登记）：现场补生成
    # 一次并写盘，之后的请求直接命中；原图解不开才 404。顺带补登记 thumb_rel。
    from ..thumbnails import ensure_photo_thumbs
    rel = asset.thumb_rel or f"_lazy/{asset.id}{Path(asset.original_name or 'x.jpg').suffix or '.jpg'}"
    src = _abs_stored(asset)
    if src.exists():
        small_t, large_t = ensure_photo_thumbs(src, rel)
        p = (small_t if size_px == settings.thumb_small else large_t) or \
            thumb_path_for(rel, size_px)
        if p.exists():
            if not asset.thumb_rel:
                asset.thumb_rel = rel
                db.commit()
            return Response(content=p.read_bytes(), media_type="image/jpeg")
    raise HTTPException(404, "缩略图不存在")


class _TrackedVideoResponse(FileResponse):
    """登记 ASGI 任务的 FileResponse：流式传输期间把当前任务记入 streams.REGISTRY，
    供删除端点掐断活跃流、释放文件句柄（否则移回收站撞错误码 32）。"""

    def __init__(self, path, asset_id: str, **kw):
        super().__init__(path, **kw)
        self._tracked_asset = asset_id

    async def __call__(self, scope, receive, send):
        import asyncio
        from ..streams import track, untrack
        task = asyncio.current_task()
        if task is not None:
            track(self._tracked_asset, task)
        try:
            await super().__call__(scope, receive, send)
        finally:
            if task is not None:
                untrack(self._tracked_asset, task)


@router.get("/assets/{asset_id}/file")
def file(asset_id: str, download: int = 0, db: Session = Depends(get_db)) -> Response:
    asset = _get_any_asset(db, asset_id)
    from ..storage import resolve_stored
    p = resolve_stored(asset.stored_path)
    if not p.exists():
        raise HTTPException(404, "原文件不存在")
    mime = "video/mp4" if asset.media_type == "video" else "image/jpeg"
    if asset.media_type == "video":
        # 视频响应登记到流注册表：删除端点据此掐断活跃流释放句柄（streams.py）
        return _TrackedVideoResponse(p, asset.id, media_type=mime,
                                     filename=asset.original_name if download else None)
    if download:
        return FileResponse(p, media_type=mime, filename=asset.original_name)
    # 流式返回：FileResponse 分块读盘并支持 HTTP Range/206 分段请求，
    # 浏览器视频可边下边播、拖进度条，不再整段下载完才能播放
    return FileResponse(p, media_type=mime)


_DISPLAY_MAX = 2048


def _is_browser_image(p: Path) -> bool:
    """按文件魔数判断浏览器能否直接显示（HEIC 可能挂着 .jpg 扩展名同步过来）。"""
    try:
        with open(p, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    if head[:3] == b"\xff\xd8\xff":                      # JPEG
        return True
    if head[:8] == b"\x89PNG\r\n\x1a\n":                 # PNG
        return True
    if head[:4] in (b"GIF8",):                           # GIF
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":    # WebP
        return True
    if head[:2] == b"BM":                                # BMP
        return True
    return False


@router.get("/assets/{asset_id}/display")
def display(asset_id: str, db: Session = Depends(get_db)) -> Response:
    """查看器专用大图：浏览器能直接显示的格式返回原文件；
    HEIC/HEIF/TIFF 等浏览器不支持的格式现场转成 JPEG（≤2048px）并缓存到 data/displays。"""
    asset = _get_any_asset(db, asset_id)
    p = _abs_stored(asset)
    if not p.exists():
        raise HTTPException(404, "原文件不存在")
    if _is_browser_image(p):
        return FileResponse(p, media_type="image/jpeg")
    disp_dir = settings.data_dir / "displays"
    disp_dir.mkdir(parents=True, exist_ok=True)
    out = disp_dir / f"{asset.id}.jpg"
    if not out.exists():
        try:
            from PIL import Image, ImageOps

            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((_DISPLAY_MAX, _DISPLAY_MAX), Image.LANCZOS)
                im.convert("RGB").save(out, "JPEG", quality=88)
        except Exception:  # noqa: BLE001
            if out.exists():
                out.unlink(missing_ok=True)
            raise HTTPException(500, "无法解码该格式，请下载原文件查看")
    return FileResponse(out, media_type="image/jpeg")


@router.post("/assets/{asset_id}/open")
def open_externally(asset_id: str, db: Session = Depends(get_db),
                    _: None = Depends(require_session)) -> dict:
    """用操作系统默认程序打开原文件（Windows 下即默认图片/视频查看器）。"""
    import sys
    asset = _get_asset(db, asset_id)
    p = _abs_stored(asset)
    if not p.exists():
        raise HTTPException(404, "原文件不存在")
    try:
        if sys.platform == "win32":
            os.startfile(str(p))            # noqa: attribute 仅 Windows 提供
        else:
            import subprocess
            subprocess.Popen(["xdg-open", str(p)])
    except OSError as e:
        raise HTTPException(500, f"无法用系统默认程序打开：{e}")
    return {"ok": True}


@router.post("/assets/{asset_id}/reveal")
def reveal_in_explorer(asset_id: str, db: Session = Depends(get_db),
                       _: None = Depends(require_session)) -> dict:
    """在 Windows 文件管理器（资源管理器）中打开所在文件夹并选中该文件。"""
    import sys
    import subprocess
    asset = _get_asset(db, asset_id)
    p = _abs_stored(asset)
    if not p.exists():
        raise HTTPException(404, "原文件不存在")
    try:
        if sys.platform == "win32":
            # explorer /select 会打开文件所在文件夹并选中该文件
            subprocess.Popen(f'explorer /select,"{p}"', shell=True)
        else:
            subprocess.Popen(["xdg-open", str(p.parent)])
    except OSError as e:
        raise HTTPException(500, f"无法打开文件管理器：{e}")
    return {"ok": True}


# ---------- 内部 ----------

def _get_asset(db: Session, asset_id: str) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.trashed:
        raise HTTPException(404, "资产不存在")
    return asset


def _get_any_asset(db: Session, asset_id: str) -> Asset:
    """允许访问回收站中的资产（预览用）。"""
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "资产不存在")
    return asset


def _abs_stored(a: Asset) -> Path:
    """资产的绝对路径：原地索引存的是绝对路径，普通入库按当前/历史根探测。"""
    from ..storage import resolve_stored
    return resolve_stored(a.stored_path)


def _asset_dto(a: Asset) -> dict:
    return {
        "id": a.id,
        "kind": a.kind,
        "media_type": a.media_type,
        "name": a.original_name,
        "captured_at": a.captured_at.isoformat() if a.captured_at else None,
        "width": a.width,
        "height": a.height,
        "duration_s": a.duration_s,
        "camera_model": a.camera_model,
        "gps_lat": a.gps_lat,
        "gps_lon": a.gps_lon,
        "focal_length": a.focal_length,
        "f_number": a.f_number,
        "exposure": a.exposure,
        "iso": a.iso,
        "place_city": a.place_city,
        "place_poi": a.place_poi,
        "favorite": a.favorite,
        "hidden": a.hidden,
        "trashed": a.trashed,
        "deleted_at": a.deleted_at.isoformat() if a.deleted_at else None,
        "size": a.size,
        "folder": str(_abs_stored(a).parent),
    }


# ---------- 文件夹视图（按导入目录及子目录聚合） ----------

def _dirmatches(path: str) -> set[str]:
    """返回一个目录的规范化形式（含映射盘符解析后的形式），用于前缀匹配。"""
    norm = os.path.normpath(path).rstrip("\\/")
    out = {norm.lower()}
    try:
        out.add(os.path.normpath(os.path.realpath(norm)).rstrip("\\/").lower())
    except OSError:
        pass
    return out


@router.get("/folders")
def folders(db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> list[dict]:
    """列出导入根目录及其子目录（原地索引资产），带子树照片数。

    注意：映射盘（如 Y:\\）的资产 stored_path 是解析后的 UNC 路径，
    因此同时匹配注册路径与其 realpath 两种形式；相对路径用前缀裁剪而非 relpath
    （relpath 跨挂载点会抛 ValueError）。
    """
    from collections import Counter
    roots = db.execute(select(ImportFolder)).scalars().all()
    paths = db.execute(select(Asset.stored_path).where(Asset.trashed.is_(False))).scalars().all()

    result = []
    for r in roots:
        variants = _dirmatches(r.path)          # 小写规范形（注册路径 + realpath）
        try:
            real = os.path.normpath(os.path.realpath(r.path))
        except OSError:
            real = r.path
        dirs: Counter = Counter()
        for sp in paths:
            n = os.path.normpath(sp)
            if not os.path.isabs(n):
                continue
            nl = n.lower()
            for m in variants:
                if nl.startswith(m + "\\"):
                    dirs[os.path.dirname(n)] += 1
                    break
        if not dirs:
            result.append({"id": r.id, "path": r.path, "realpath": real,
                           "name": os.path.basename(r.path) or r.path,
                           "count": 0, "subdirs": []})
            continue

        def rel_of(d: str) -> str:
            dl = d.lower()
            for m in variants:
                if dl.startswith(m + "\\"):
                    rest = d[len(m) + 1:]
                    return rest.replace("\\", "/")
            return ""

        def subtree(d: str) -> int:
            """d 目录自身 + 所有子目录的照片总数。"""
            dlo = d.lower()
            return sum(c for dd, c in dirs.items()
                       if dd.lower() == dlo or dd.lower().startswith(dlo + "\\"))

        subdirs = [{"path": d, "rel": rel_of(d), "count": subtree(d)}
                   for d, _ in sorted(dirs.items(), key=lambda kv: kv[0].lower())
                   if rel_of(d)]
        root_count = sum(c for d, c in dirs.items()
                         if any(d.lower() == m or d.lower().startswith(m + "\\")
                                for m in variants))
        result.append({"id": r.id, "path": r.path, "realpath": real,
                       "name": os.path.basename(r.path) or r.path,
                       "count": root_count, "subdirs": subdirs})
    return result


@router.get("/folder-assets")
def folder_assets(path: str, cursor: str | None = None,
                  db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """某文件夹（含子目录）下的资产，时间倒序游标分页。"""
    conds = []
    for m in _dirmatches(path):
        esc = m.replace("\\", "\\\\")            # LIKE 转义：反斜杠与通配符
        esc = esc.replace("%", "\\%").replace("_", "\\_")
        conds.append(Asset.stored_path.like(esc + "\\\\%", escape="\\"))
    if not conds:
        return {"items": [], "next_cursor": None, "has_more": False}
    stmt = select(Asset).where(Asset.trashed.is_(False), Asset.hidden.is_(False),
                               or_(*conds))
    return _query_page(stmt, cursor, db)
