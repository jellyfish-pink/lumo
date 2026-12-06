"""AI 功能 API：语义搜索、人物管理、索引状态。"""
from __future__ import annotations

import io
import uuid

import numpy as np
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete, func, select, update as sa_update
from sqlalchemy.orm import Session

from ..ai import engine, available, faces_available
from ..ai_index import ai_status
from ..db import get_db
from ..models import Asset, Face, Person
from ..thumbnails import thumb_path_for
from ..config import settings
from .library import _asset_dto
from .system import require_session, require_viewer

router = APIRouter(prefix="/api", tags=["ai"])

SEARCH_THRESHOLD = 0.25   # 余弦低于此值不返回（避免不相关结果）
SEARCH_LIMIT_DEFAULT = 24


@router.get("/ai/status")
def ai_state(_: None = Depends(require_session)) -> dict:
    return {**ai_status,
            "models": {"clip": available(), "faces": faces_available()}}


@router.get("/library/search-ai")
def search_ai(q: str, limit: int | None = None,
              db: Session = Depends(get_db), _: None = Depends(require_viewer)) -> dict:
    """CLIP 语义搜索：中文/英文自然语言 → 最相似的照片。

    鉴权用 require_viewer：Web 会话或已配对设备令牌（手机 App）皆可，只读查询。
    limit 缺省时读设置项 ai_search_limit（设置页可改），低关联度结果
    低于 SEARCH_THRESHOLD 的始终过滤，不足额强凑。
    """
    if not available():
        raise HTTPException(503, "AI 模型未就绪")
    q = (q or "").strip()
    if not q:
        return {"query": q, "items": []}
    if limit is None or limit <= 0:
        from ..ai_index import get_setting
        saved = get_setting(db, "ai_search_limit")
        limit = int(saved) if saved else SEARCH_LIMIT_DEFAULT
    limit = max(1, min(200, limit))
    qvec = engine.embed_texts([q])[0].astype(np.float32)

    rows = db.execute(
        select(Asset.id, Asset.embedding).where(
            Asset.embedding.isnot(None), Asset.trashed.is_(False), Asset.hidden.is_(False))
    ).all()
    if not rows:
        return {"query": q, "items": [], "indexed": False}

    ids = [r[0] for r in rows]
    mat = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
    sims = mat @ qvec
    order = np.argsort(sims)[::-1][:limit]
    results = [(ids[i], float(sims[i])) for i in order if sims[i] >= SEARCH_THRESHOLD]

    items = []
    for aid, score in results:
        asset = db.get(Asset, aid)
        if asset is None:
            continue
        d = _asset_dto(asset)
        d["score"] = round(score, 3)
        items.append(d)
    return {"query": q, "items": items, "indexed": True}


@router.get("/persons")
def list_persons(include_hidden: bool = False,
                 db: Session = Depends(get_db),
                 _: None = Depends(require_viewer)) -> list[dict]:
    """人物列表（按照片数倒序）。默认不含已隐藏，include_hidden=1 时全部返回。

    人物隐藏仅是列表收起（照片不动），不含隐私内容，无需解锁令牌。
    未命名人物少于「人物最少照片数」（设置页 min_person_photos）的不列出——
    列表级实时过滤，保存设置即生效、对历史数据同样生效，无需重新聚类。
    用户手动命名的人物始终显示（命名即用户确认）。
    """
    stmt = (
        select(Person.id, Person.name, Person.hidden,
               func.count(func.distinct(Face.asset_id)).label("cnt"))
        .join(Face, Face.person_id == Person.id)
        .join(Asset, Asset.id == Face.asset_id)
        .where(Asset.trashed.is_(False), Asset.hidden.is_(False))   # 计数与照片页口径一致：不含回收站/隐藏照片、按照片去重
        .group_by(Person.id).order_by(func.count(func.distinct(Face.asset_id)).desc())
    )
    if not include_hidden:
        stmt = stmt.where(Person.hidden.is_(False))
    rows = db.execute(stmt).all()

    import re as _re
    _auto_name = _re.compile(r"^人物 \d+$")
    min_photos = None
    if not include_hidden:   # 管理已隐藏视图不过滤，保证能看到全部
        from ..ai_index import _get_min_photos
        min_photos = _get_min_photos(db)

    out = []
    for pid, name, hidden, cnt in rows:
        if min_photos is not None and cnt < min_photos and (not name or _auto_name.match(name)):
            continue
        # 封面脸只从「已生成缩略图」的照片里选：锚点照片若缩略图缺失，
        # 整个人物在列表里就会显示不出来（实机 7/73 人物封面 404 的根因）
        face = db.execute(
            select(Face).join(Asset, Asset.id == Face.asset_id)
            .where(Face.person_id == pid, Asset.thumb_rel.isnot(None))
            .order_by(Face.w.desc()).limit(1)
        ).scalar_one_or_none()
        out.append({"id": pid, "name": name, "count": cnt, "hidden": bool(hidden),
                    "cover_face_id": face.id if face else None})
    return out


class RenameBody(BaseModel):
    name: str


@router.post("/persons/{person_id}/rename")
def rename_person(person_id: str, body: RenameBody,
                  db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    p = db.get(Person, person_id)
    if p is None:
        raise HTTPException(404, "人物不存在")
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "名字不能为空")
    p.name = name[:64]
    db.commit()
    return {"status": "renamed", "id": person_id, "name": p.name}


class HideBody(BaseModel):
    hidden: bool


@router.post("/persons/{person_id}/hide")
def hide_person(person_id: str, body: HideBody,
                db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    """隐藏/恢复一个人物（隐藏后不在人物列表显示，数据保留，随时可恢复）。

    人物隐藏只是收起列表项，照片本身不动也不进隐私空间，因此不要求隐私密码
    （与单张照片隐藏不同：那个会把照片挪进隐私空间）。
    """
    p = db.get(Person, person_id)
    if p is None:
        raise HTTPException(404, "人物不存在")
    p.hidden = body.hidden
    db.commit()
    return {"status": "ok", "id": person_id, "hidden": p.hidden}


class MergeBody(BaseModel):
    person_ids: list[str]
    target_name: str | None = None   # 合并后的人物名；空则保留目标人物现名


@router.post("/persons/merge")
def merge_persons(body: MergeBody, db: Session = Depends(get_db),
                  _: None = Depends(require_session)) -> dict:
    """把多个人物手动合并为一个。

    目标人物 = 所选中照片（脸）最多的那个，保留其 id；
    其余人物的所有脸划归目标，人物行删除（缩略图/照片本身不受影响）。
    """
    ids = list(dict.fromkeys(i for i in (body.person_ids or []) if i))
    if len(ids) < 2:
        raise HTTPException(400, "至少选择两个人物才能合并")
    found = {p.id: p for p in
             db.execute(select(Person).where(Person.id.in_(ids))).scalars()}
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(404, f"人物不存在: {missing[0]}")

    counts = dict(db.execute(
        select(Face.person_id, func.count(Face.id))
        .where(Face.person_id.in_(ids)).group_by(Face.person_id)
    ).all())
    target_id = max(ids, key=lambda i: counts.get(i, 0))
    others = [i for i in ids if i != target_id]

    # 若参与合并的人物已有组（此前合并过），沿用该组；否则新建组
    existing_gid = db.execute(
        select(Face.group_id).where(
            Face.person_id.in_(ids), Face.group_id.isnot(None))
        .limit(1)
    ).scalar()
    gid = existing_gid or uuid.uuid4().hex

    db.execute(sa_update(Face).where(Face.person_id.in_(others))
               .values(person_id=target_id))
    # 合并组的所有脸统一标记：重聚类时强制保持同一人物
    db.execute(sa_update(Face).where(Face.person_id == target_id)
               .values(group_id=gid))
    db.execute(sa_delete(Person).where(Person.id.in_(others)))
    if body.target_name and body.target_name.strip():
        found[target_id].name = body.target_name.strip()[:64]
    db.commit()
    return {"status": "merged", "target_id": target_id,
            "merged_count": len(others),
            "face_count": counts.get(target_id, 0) + sum(counts.get(o, 0) for o in others)}


class ReclusterBody(BaseModel):
    threshold: float | None = None    # 不传则用设置页配置的当前阈值
    min_photos: int | None = None     # 不传则用设置页配置的最少照片数


@router.post("/persons/recluster")
def recluster(body: ReclusterBody, _: None = Depends(require_session)) -> dict:
    """全局重新聚类全部人脸。阈值越小合并越激进（人物越少），范围 0.25~0.60。

    阈值与「人物最少照片数」均在设置页配置；不传时用当前生效值。
    """
    from .. import ai as _ai
    from ..ai_index import recluster_persons
    th = body.threshold if body.threshold is not None else _ai.CLUSTER_THRESHOLD
    return recluster_persons(th, min_photos=body.min_photos)


@router.post("/persons/rescan-faces")
def rescan_faces(_: None = Depends(require_session)) -> dict:
    """后台重扫全部照片人脸（应用侧脸/背影过滤），完成后自动重新聚类。

    进度看 GET /api/ai/status 的 rescanning / rescan_done / rescan_total。
    """
    from ..ai_index import ai_status, start_rescan_faces
    if ai_status.get("rescanning"):
        raise HTTPException(409, "人脸重扫正在进行中，请稍候")
    if not start_rescan_faces():
        raise HTTPException(503, "无法启动重扫：人脸模型不可用")
    return {"status": "started"}


@router.post("/persons/{person_id}/split")
def split_person(person_id: str, db: Session = Depends(get_db),
                 _: None = Depends(require_session)) -> dict:
    """把一个人物拆开：对其内部人脸按特征单独细分，能拆出 ≥2 部分则拆。

    - 拆分阈值从当前聚类阈值逐步收紧（+0.04 一档）直到拆出多部分或到顶
    - 拆出部分中照片最多的一块继承原名，其余命名「原名 ·2」「原名 ·3」…
    - 拆分后清除这些脸的合并组标记（下次重聚类不再强制合并）
    """
    from .. import ai as _ai
    faces = db.execute(
        select(Face.id, Face.embedding).where(Face.person_id == person_id)
    ).all()
    person = db.get(Person, person_id)
    if person is None:
        raise HTTPException(404, "人物不存在")
    if len(faces) < 2:
        raise HTTPException(400, "该人物只有不足 2 张脸，无法拆分")

    def _cluster(th: float) -> list[list[int]]:
        """内部质心贪心聚类，返回簇（下标列表）。"""
        vecs = [np.frombuffer(f[1], dtype=np.float32) for f in faces]
        order = sorted(range(len(vecs)),
                       key=lambda i: -float(np.linalg.norm(vecs[i])))
        out: list[list[int]] = []
        for i in order:
            best, best_sim = None, 0.0
            for k, c in enumerate(out):
                cen = np.mean([vecs[j] for j in c], axis=0)
                sim = float(np.dot(cen, vecs[i]) /
                            (np.linalg.norm(cen) * np.linalg.norm(vecs[i]) + 1e-8))
                if sim > best_sim:
                    best, best_sim = k, sim
            if best is not None and best_sim >= th:
                out[best].append(i)
            else:
                out.append([i])
        return out

    th = _ai.CLUSTER_THRESHOLD
    parts: list[list[int]] = []
    for step in range(5):          # 0.28 → 0.32 → 0.36 → 0.40 → 0.44
        parts = _cluster(th + 0.04 * step)
        if len(parts) >= 2:
            break
    if len(parts) < 2:
        raise HTTPException(400,
                            "该人物的所有脸特征都非常相似，自动拆分无法分开；"
                            "可到「设置」调大聚类阈值后重新聚类")

    parts.sort(key=len, reverse=True)
    base_name = person.name
    # 拆出的部分建人物：第一块继承原名
    for rank, part in enumerate(parts):
        if rank == 0:
            db.execute(sa_update(Face).where(Face.id.in_([faces[i][0] for i in part]))
                       .values(group_id=None))
            continue   # 原人物行保留
        p = Person(name=f"{base_name} ·{rank + 1}")
        p.hidden = person.hidden
        db.add(p)
        db.flush()
        db.execute(sa_update(Face).where(Face.id.in_([faces[i][0] for i in part]))
                   .values(person_id=p.id, group_id=None))
    db.commit()
    from ..ai_index import _refresh_counts
    _refresh_counts()
    return {"status": "split", "parts": len(parts),
            "new_persons": len(parts) - 1,
            "kept_faces": len(parts[0])}


@router.get("/persons/{person_id}/assets")
def person_assets(person_id: str, db: Session = Depends(get_db),
                  _: None = Depends(require_viewer)) -> list[dict]:
    """包含这个人的所有照片（按拍摄时间倒序）。"""
    rows = db.execute(
        select(Asset).join(Face, Face.asset_id == Asset.id)
        .where(Face.person_id == person_id, Asset.trashed.is_(False),
               Asset.hidden.is_(False))   # 隐藏照片不进人物页（时间线口径一致）
        .order_by(Asset.captured_at.desc().nullslast())
    ).scalars().unique().all()
    return [_asset_dto(a) for a in rows]


@router.get("/faces/{face_id}/image")
def face_image(face_id: str, db: Session = Depends(get_db)) -> Response:
    """人脸裁切预览（从 1024px 大缩略图裁出，带 25% 余量）。

    不做会话鉴权：与 /thumbnail 一致，供 <img> 标签直接加载。
    """
    face = db.get(Face, face_id)
    if face is None:
        raise HTTPException(404, "人脸不存在")
    asset = db.get(Asset, face.asset_id)
    if asset is None or not asset.thumb_rel:
        raise HTTPException(404, "原图不存在")
    from PIL import Image
    from ..storage import resolve_stored
    from ..thumbnails import ensure_photo_thumbs
    p = thumb_path_for(asset.thumb_rel, settings.thumb_large)
    if not p.exists():
        # 缩略图文件缺失（如生成时失败）：现场补生成一次再裁
        src = resolve_stored(asset.stored_path or "")
        if not src.exists():
            raise HTTPException(404, "缩略图不存在")
        _, large_t = ensure_photo_thumbs(src, asset.thumb_rel)
        p = large_t or p
        if not p.exists():
            raise HTTPException(404, "缩略图不存在")
    with Image.open(p) as im:
        im = im.convert("RGB")
        iw, ih = im.size
        mx, my = int(face.w * 0.25), int(face.h * 0.25)
        box = (max(0, face.x - mx), max(0, face.y - my),
               min(iw, face.x + face.w + mx), min(ih, face.y + face.h + my))
        crop = im.crop(box)
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=88)
    return Response(content=buf.getvalue(), media_type="image/jpeg")


class AssignBody(BaseModel):
    person_id: str | None = None


@router.post("/faces/{face_id}/assign")
def assign_face(face_id: str, body: AssignBody,
                db: Session = Depends(get_db), _: None = Depends(require_session)) -> dict:
    """把这张脸指派给某个人（person_id 为空则新建人物）。"""
    face = db.get(Face, face_id)
    if face is None:
        raise HTTPException(404, "人脸不存在")
    if body.person_id:
        p = db.get(Person, body.person_id)
        if p is None:
            raise HTTPException(404, "目标人物不存在")
        face.person_id = body.person_id
    else:
        person = Person(name="未命名")
        db.add(person)
        db.flush()
        face.person_id = person.id
    db.commit()
    return {"status": "assigned", "face_id": face_id, "person_id": face.person_id}
