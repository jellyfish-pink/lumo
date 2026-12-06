"""AI 后台索引线程：为所有照片计算 CLIP 语义向量 + 检测人脸并聚类。

- 每 15 秒检查一轮待处理资产（embedding 为空的），每批 8 张
- 图像向量从 1024px 大缩略图计算（省去读原图的网络/磁盘开销）
- 人脸特征存 Face 表，自动与已有 Person 聚类归并（余弦 >= 0.42）
- 状态放在 ai_status 字典，供 /api/ai/status 展示进度
"""
from __future__ import annotations

import logging
import threading
import time

import numpy as np
from sqlalchemy import select

from . import ai as _ai
from .ai import engine, available, faces_available
from .autoscan import get_setting, set_setting
from .config import settings
from .db import get_session
from .models import Asset, Face, Person
from .thumbnails import thumb_path_for

log = logging.getLogger("photovault.ai_index")

ai_status: dict = {
    "enabled": False,
    "image_total": 0,
    "image_done": 0,
    "face_assets_done": 0,
    "faces_found": 0,
    "persons": 0,
    "error": None,
    "rescanning": False,
    "rescan_total": 0,
    "rescan_done": 0,
    "rescan_error": None,
}

_stop = threading.Event()
_rescan_lock = threading.Lock()


def start() -> None:
    if not available():
        log.warning("AI 模型文件缺失，语义索引不启动")
        return
    # 恢复用户上次选择的聚类阈值
    with get_session() as db:
        saved = get_setting(db, "cluster_threshold")
    if saved:
        try:
            _ai.set_cluster_threshold(float(saved))
            log.info("聚类阈值恢复为 %.2f", _ai.CLUSTER_THRESHOLD)
        except ValueError:
            pass
    threading.Thread(target=_loop, name="pv-ai-index", daemon=True).start()
    ai_status["enabled"] = True
    log.info("AI 索引线程已启动")


def stop() -> None:
    _stop.set()


def _person_centroids(db) -> dict[str, np.ndarray]:
    """每个人物的固定锚点特征（该人物面积最大的脸，不随成员漂移）。

    早期实现用全簇均值质心：簇一大，均值就趋近「全库平均脸」，而库内脸
    与平均脸的相似度普遍过阈值（实测 p50≈0.33 > 阈值 0.28），新脸会
    滚雪球式涌入同一人物（6 万张库曾把 69% 的脸合成一个人）。改用固定
    锚点后归属只取决于「是否像该人物最有代表性的一张脸」。
    """
    rows = db.execute(select(Face.person_id, Face.embedding, Face.w, Face.h)
                      .where(Face.person_id.is_not(None))).all()
    best: dict[str, tuple[int, np.ndarray]] = {}
    for pid, emb, w, h in rows:
        area = (w or 0) * (h or 0)
        if pid not in best or area > best[pid][0]:
            best[pid] = (area, np.frombuffer(emb, dtype=np.float32))
    return {pid: v for pid, (_area, v) in best.items()}


def _imread_unicode(path: str):
    """cv2.imread 在 Windows 上打不开非 ASCII 路径，用 fromfile+imdecode 替代。"""
    import cv2
    try:
        return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


def _process_batch(batch: list[Asset]) -> None:
    from PIL import Image
    from .thumbnails import generate_photo_thumbs
    from .trash import resolve_stored

    paths = [thumb_path_for(a.thumb_rel, settings.thumb_large) for a in batch]
    usable: list[tuple[Asset, str]] = []
    no_thumb: list[Asset] = []
    for a, p in zip(batch, paths):
        if p.exists():
            usable.append((a, str(p)))
            continue
        # 大缩略图缺失：现场从原文件补生成（常见于早期导入失败/缓存被清）
        regen_ok = False
        if a.media_type == "photo":
            try:
                src = resolve_stored(a.stored_path)
                if src.exists():
                    small, large = generate_photo_thumbs(src, a.thumb_rel)
                    regen_ok = large is not None and large.exists()
            except Exception:  # noqa: BLE001
                regen_ok = False
        if regen_ok:
            usable.append((a, str(p)))
        else:
            no_thumb.append(a)

    if not usable:
        _mark_skipped(no_thumb)
        return

    imgs = [Image.open(p).convert("RGB") for _, p in usable]
    embs = engine.embed_images(imgs)

    from sqlalchemy import update as sa_update

    with get_session() as db:
        centroids = _person_centroids(db)

    for (asset, path), vec in zip(usable, embs):
        # 人脸检测放在任何事务之外（耗时 ~1s/张），写库一律短事务，
        # 避免与导入扫描等并发写互相锁死（曾致 database is locked）
        faces = []
        if faces_available():
            bgr = _imread_unicode(path)
            if bgr is not None:
                try:
                    faces = engine.detect_and_embed_faces(bgr)
                except Exception as e:  # noqa: BLE001
                    log.warning("人脸检测失败 %s: %s", asset.original_name, e)
                    faces = []

        with get_session() as db:
            # asset 是外层会话的游离对象，必须用 UPDATE 语句落库
            db.execute(sa_update(Asset).where(Asset.id == asset.id)
                       .values(embedding=vec.astype(np.float32).tobytes()))

            for f in faces:
                pid = None
                best, best_sim = None, 0.0
                for p, c in centroids.items():
                    sim = float(np.dot(c, f["feature"]) /
                                (np.linalg.norm(c) * np.linalg.norm(f["feature"]) + 1e-8))
                    if sim > best_sim:
                        best, best_sim = p, sim
                if best is not None and best_sim >= _ai.CLUSTER_THRESHOLD:
                    pid = best
                else:
                    person = Person(name=f"人物 {len(centroids) + 1}")
                    db.add(person)
                    db.flush()
                    pid = person.id
                    centroids[pid] = f["feature"]
                db.add(Face(
                    asset_id=asset.id, person_id=pid,
                    x=f["bbox"][0], y=f["bbox"][1],
                    w=f["bbox"][2], h=f["bbox"][3],
                    embedding=f["feature"].tobytes(),
                ))
    _mark_skipped(no_thumb)


def _mark_skipped(assets: list[Asset]) -> None:
    """缩略图/原文件都无法提供 → 写入零向量标记（余弦恒为 0，不参与搜索命中）。"""
    if not assets:
        return
    from sqlalchemy import update as sa_update
    zero = np.zeros(512, dtype=np.float32).tobytes()
    with get_session() as db:
        for a in assets:
            db.execute(sa_update(Asset).where(Asset.id == a.id).values(embedding=zero))
    log.info("AI 索引跳过 %d 张（缩略图与原文件均不可用）", len(assets))


def start_rescan_faces() -> bool:
    """后台重扫全部照片的人脸（应用新的正脸过滤），完成后自动重新聚类。"""
    if not faces_available():
        return False
    if not _rescan_lock.acquire(blocking=False):
        return False
    threading.Thread(target=_rescan_loop, name="pv-face-rescan", daemon=True).start()
    return True


def _rescan_loop() -> None:
    from sqlalchemy import delete as sa_delete
    try:
        with get_session() as db:
            ids = [r[0] for r in db.execute(
                select(Asset.id).where(
                    Asset.thumb_rel.isnot(None), Asset.trashed.is_(False))
                .order_by(Asset.created_at.desc())).all()]
        ai_status.update(rescanning=True, rescan_total=len(ids),
                         rescan_done=0, rescan_error=None)
        log.info("人脸重扫开始：%d 张照片", len(ids))
        with get_session() as db:
            db.execute(sa_delete(Face))   # 清空旧脸，重扫后重新聚类
            db.commit()
        _refresh_counts()

        for aid in ids:
            # 先用短事务取资产信息，检测等耗时操作放在任何事务之外，
            # 避免与导入扫描等并发写互相锁死
            with get_session() as db:
                a = db.get(Asset, aid)
                if a is None or not a.thumb_rel:
                    ai_status["rescan_done"] += 1
                    continue
                thumb_rel, media_type, stored = a.thumb_rel, a.media_type, a.stored_path
            p = thumb_path_for(thumb_rel, settings.thumb_large)
            bgr = _imread_unicode(str(p)) if p.exists() else None
            if bgr is None:
                # 大缩略图缺失：从原文件补生成（老照片常见）
                try:
                    if media_type == "photo":
                        from .thumbnails import generate_photo_thumbs
                        from .trash import resolve_stored
                        src = resolve_stored(stored)
                        if src.exists():
                            generate_photo_thumbs(src, thumb_rel)
                            bgr = _imread_unicode(str(p)) if p.exists() else None
                except Exception:  # noqa: BLE001
                    bgr = None
            faces = []
            if bgr is not None:
                try:
                    faces = engine.detect_and_embed_faces(bgr)
                except Exception as e:  # noqa: BLE001
                    log.warning("人脸重扫失败：%s", e)
                    faces = []
            if faces:
                with get_session() as db:
                    for f in faces:
                        db.add(Face(
                            asset_id=aid, person_id=None,
                            x=f["bbox"][0], y=f["bbox"][1],
                            w=f["bbox"][2], h=f["bbox"][3],
                            embedding=f["feature"].tobytes(),
                        ))
            ai_status["rescan_done"] += 1

        n = recluster_persons(_ai.CLUSTER_THRESHOLD)
        log.info("人脸重扫完成：%d 张脸 → %d 个人物", n["faces"], n["clusters"])
    except Exception as e:  # noqa: BLE001
        ai_status["rescan_error"] = str(e)
        log.exception("人脸重扫异常")
    finally:
        ai_status["rescanning"] = False
        _rescan_lock.release()
        _refresh_counts()


def _get_min_photos(db) -> int:
    """人物最少照片数（设置页可调），默认 5。"""
    v = get_setting(db, "min_person_photos")
    try:
        return max(1, int(v)) if v else 5
    except ValueError:
        return 5


def recluster_persons(threshold: float | None = None, min_photos: int | None = None) -> dict:
    """全局重新聚类所有已检出的人脸（解决增量聚类拆分过碎的问题）。

    - 所有脸按面积降序（大脸特征更可靠）做锚点贪心聚类，一次成型
    - oversized 簇（> 全库 30%）自动罢免锚点重跑，防「平均脸」锚点塌缩
    - 归属复核：与人物质心相似度过低（中位数-0.18，下限 0.25）的游离脸剔除
    - 已命名的旧人物若大部分成员进入同一新簇，新簇继承其名字与隐藏状态
    - 少于 min_photos 张照片且无用户命名的碎簇不建人物（脸保留，person_id 置空）
    - 重建 persons 表；照片、缩略图本身不受影响
    - threshold / min_photos 不传时读设置页保存的值
    """
    from collections import Counter
    from sqlalchemy import delete as sa_delete, update as sa_update

    with get_session() as db:
        if threshold is None:
            saved = get_setting(db, "cluster_threshold")
            threshold = float(saved) if saved else _ai.CLUSTER_THRESHOLD
        threshold = max(0.25, min(0.60, float(threshold)))
        if min_photos is None:
            min_photos = _get_min_photos(db)
        min_photos = max(1, int(min_photos))
        rows = db.execute(
            select(Face.id, Face.person_id, Face.w, Face.h, Face.embedding,
                   Face.group_id)
        ).all()
        if not rows:
            return {"clusters": 0, "faces": 0, "threshold": threshold,
                    "min_photos": min_photos, "dropped": 0}

        faces = sorted(rows, key=lambda r: r[2] * r[3], reverse=True)
        # (face_id, 旧pid, 组id, 特征向量)，面积降序
        pairs = [(fid, old_pid, gid, np.frombuffer(emb, dtype=np.float32))
                 for fid, old_pid, _w, _h, emb, gid in faces]

        def _greedy(items: list[tuple], th: float) -> list[dict]:
            """锚点不漂移的贪心聚类：簇中心固定为建簇第一张脸（面积最大的脸），
            与增量聚类（_person_centroids 的固定锚点策略）保持一致。
            漂移质心（全簇均值）在大库上会滚雪球吸收（曾把 69~83% 的脸
            合成一个人）。"""
            cls: list[dict] = []
            for fid, old_pid, gid, v in items:
                best, best_sim = None, 0.0
                for c in cls:
                    a = c["anchor"]
                    sim = float(np.dot(a, v) /
                                (np.linalg.norm(a) * np.linalg.norm(v) + 1e-8))
                    if sim > best_sim:
                        best, best_sim = c, sim
                if best is not None and best_sim >= th:
                    best["n"] += 1
                    best["faces"].append((fid, old_pid, gid, v))
                else:
                    cls.append({"anchor": v.copy(), "n": 1,
                                "faces": [(fid, old_pid, gid, v)]})
            return cls

        # 用户手动合并组优先：每个组直接预置为一个簇（锚点=组内面积最大的
        # 脸），组内脸不再参与聚类。此前用并查集把「含组标记的贪心簇」强制
        # 合一，不同组的脸若被贪心聚进同一簇会级联通，把周围大片脸串成
        # 一个巨型簇（本机曾合成 390 张）。
        grouped: dict[str, list[tuple]] = {}
        ungrouped: list[tuple] = []
        for p in pairs:
            if p[2]:
                grouped.setdefault(p[2], []).append(p)
            else:
                ungrouped.append(p)
        clusters: list[dict] = []
        for fs in grouped.values():
            clusters.append({"anchor": fs[0][3].copy(), "n": len(fs),
                             "faces": list(fs)})
        clusters.extend(_greedy(ungrouped, threshold))

        old = {p.id: p for p in db.execute(select(Person)).scalars()}

        # 巨型簇防塌缩：贪心聚类里「特征接近全库平均脸」的脸当上锚点后，
        # 对大多数脸的相似度都过阈值，会把全库吸进一个簇（本机与 6 万张库
        # 都出现过 69~83% 合成一簇，且罢免单张锚点后别的准平均脸会接棒）。
        # 判别：对簇计算「去均值空间」的平均两两相似度——真人簇内聚度高
        # （实测 0.29~0.53），混合塌缩簇接近随机（实测 0.003~0.115）。
        # 确认是混合体才在去均值空间内部拆分（真人簇原样保留）。
        # 检测范围：所有 ≥ mix_min 张的簇——6 万张库上 4899 大簇拆开后，
        # 40~100 张的中型混合簇（自拍+婴儿+他人混在一起）是尾部错图的
        # 主要来源，只查超大簇会漏掉它们。
        mix_min = 30
        mean_v = np.stack([p[3] for p in pairs]).mean(axis=0)

        def _centered(vs: list[np.ndarray]) -> np.ndarray:
            m = np.stack([v - mean_v for v in vs]).astype(np.float32)
            m /= (np.linalg.norm(m, axis=1, keepdims=True) + 1e-8)
            return m

        def _cohesion(c: dict) -> float:
            """簇在去均值空间的平均两两相似度（混合塌缩簇≈0，真人簇≥0.29）。"""
            n = len(c["faces"])
            if n < 2:
                return 1.0
            m = _centered([p[3] for p in c["faces"]])
            sims = m @ m.T
            iu = np.triu_indices(n, 1)
            return float(sims[iu].mean())

        def _centered_split(c: dict, th: float) -> list[dict]:
            """在去均值空间对簇内部重跑锚点贪心（faces 保留原始元组）。"""
            cvs = _centered([p[3] for p in c["faces"]])
            cls: list[dict] = []
            for p, cv in zip(c["faces"], cvs):
                best, best_sim = None, 0.0
                for cc in cls:
                    sim = float(cv @ cc["canchor"])
                    if sim > best_sim:
                        best, best_sim = cc, sim
                if best is not None and best_sim >= th:
                    best["n"] += 1
                    best["faces"].append(p)
                else:
                    cls.append({"canchor": cv, "n": 1, "faces": [p]})
            return cls

        def _split_mixture(c: dict, depth: int) -> list[dict]:
            # 含用户手动合并组的簇是用户意图，不拆
            if any(g for _, _, g, _v in c["faces"]):
                return [c]
            if depth >= 2 or len(c["faces"]) < mix_min:
                return [c]
            if _cohesion(c) >= 0.15:
                return [c]   # 内聚度足够 → 真实人物，不拆
            subs = _centered_split(c, threshold)
            if len(subs) < 2:
                return [c]
            out: list[dict] = []
            for s in subs:
                out.extend(_split_mixture(s, depth + 1))
            return out

        refined: list[dict] = []
        for c in clusters:
            refined.extend(_split_mixture(c, 0))
        clusters = refined

        # 归属复核（迭代）：与人物质心相似度过低的脸剔除（多为老照片/截图
        # 里的 小脸、糊脸误入，在人物页尾部表现为"错的离谱"的照片）。
        # 阈值取「中位数 - 0.18」与绝对下限 0.25 的较大者，且不超过中位数
        # （保证每轮至少留下一半成员）。剔除后质心变纯、余下成员相似度会
        # 下移，故最多迭代 3 轮直到不再有剔除。剔除的脸 person_id 置空
        # （照片本身不动，可手动重新归类）；少于 4 张的小簇不复核。
        strays: list[str] = []
        for _round in range(3):
            round_dropped = 0
            for c in clusters:
                n = len(c["faces"])
                if n < 4:
                    continue
                u = np.stack([p[3] for p in c["faces"]])
                u /= (np.linalg.norm(u, axis=1, keepdims=True) + 1e-8)
                centroid = u.mean(axis=0)
                centroid /= (np.linalg.norm(centroid) + 1e-8)
                sims = u @ centroid
                med = float(np.median(sims))
                cutoff = min(med, max(0.25, med - 0.18))
                kept_faces = [p for p, s in zip(c["faces"], sims) if s >= cutoff]
                if len(kept_faces) == n:
                    continue
                strays.extend(p[0] for p, s in zip(c["faces"], sims) if s < cutoff)
                round_dropped += n - len(kept_faces)
                c["faces"] = kept_faces
                c["n"] = len(kept_faces)
            if round_dropped == 0:
                break
        if strays:
            log.info("归属复核剔除 %d 张游离脸（相似度过低）", len(strays))

        remap: list[tuple[str, str | None]] = []
        auto = 1
        kept = 0
        dropped = 0
        for c in clusters:
            cnt = Counter(op for _, op, _, _v in c["faces"] if op and op in old)
            name, hidden = None, False
            if cnt:
                named = [(old[o].name, old[o].hidden, n) for o, n in cnt.items()
                         if not old[o].name.startswith("人物 ")
                         and old[o].name != "未命名"]
                if named:
                    named.sort(key=lambda x: -x[2])   # 重叠最多的优先
                    name, hidden, _ = named[0]
            grouped = any(g for _, _, g, _v in c["faces"])
            # 碎簇（照片数不足且无用户命名、也非手动合并组）不建人物，脸的归属置空
            if len(c["faces"]) < min_photos and not name and not grouped:
                dropped += 1
                remap.extend((fid, None) for fid, _, _, _v in c["faces"])
                continue
            person = Person(name="")   # 先落行拿 id
            db.add(person)
            db.flush()
            person.name = name or f"人物 {auto}"
            person.hidden = hidden
            if not name:
                auto += 1
            kept += 1
            remap.extend((fid, person.id) for fid, _, _, _v in c["faces"])
        remap.extend((fid, None) for fid in strays)   # 复核剔除的游离脸

        # 应用新归属，删除旧人物行（新人物行刚插入，不能全表删）
        for fid, pid in remap:
            db.execute(sa_update(Face).where(Face.id == fid).values(person_id=pid))
        if old:
            db.execute(sa_delete(Person).where(Person.id.in_(list(old))))
        db.commit()

    _ai.set_cluster_threshold(threshold)   # 后续增量聚类沿用同一阈值
    with get_session() as db:
        set_setting(db, "cluster_threshold", str(threshold))
        set_setting(db, "min_person_photos", str(min_photos))
    _refresh_counts()
    log.info("人脸重聚类完成：阈值 %.2f，%d 张脸 → %d 个人物（丢弃 %d 个不足 %d 张的碎簇）",
             threshold, len(faces), kept, dropped, min_photos)
    return {"clusters": kept, "faces": len(faces), "threshold": threshold,
            "min_photos": min_photos, "dropped": dropped}


_recluster_lock = threading.Lock()


def start_recluster_async() -> bool:
    """按设置页当前配置（阈值/最少照片数）后台自动重新聚类。

    正在人脸重扫或已有重聚类在跑时返回 False（跳过，避免冲突）。
    """
    if ai_status.get("rescanning"):
        return False
    if not _recluster_lock.acquire(blocking=False):
        return False

    def _run() -> None:
        try:
            n = recluster_persons()   # 都不传 → 读设置页保存的值
            log.info("设置变更后自动重聚类：%d 张脸 → %d 个人物（丢弃 %d 个碎簇）",
                     n["faces"], n["clusters"], n["dropped"])
        except Exception as e:  # noqa: BLE001
            log.exception("设置变更后自动重聚类失败")
            ai_status["recluster_error"] = str(e)
        finally:
            _recluster_lock.release()

    threading.Thread(target=_run, name="pv-recluster", daemon=True).start()
    return True


def _refresh_counts() -> None:
    from sqlalchemy import func
    with get_session() as db:
        ai_status["image_total"] = db.execute(
            select(func.count(Asset.id)).where(
                Asset.thumb_rel.isnot(None), Asset.trashed.is_(False))).scalar() or 0
        ai_status["image_done"] = db.execute(
            select(func.count(Asset.id)).where(
                Asset.thumb_rel.isnot(None), Asset.trashed.is_(False),
                Asset.embedding.isnot(None))).scalar() or 0
        ai_status["persons"] = db.execute(
            select(func.count(func.distinct(Face.person_id)))).scalar() or 0
        ai_status["faces_found"] = db.execute(select(func.count(Face.id))).scalar() or 0


def _loop() -> None:
    log.info("AI 索引循环开始")
    first = True
    while not _stop.is_set():
        try:
            if first:
                _refresh_counts()
                first = False
            with get_session() as db:
                batch = db.execute(
                    select(Asset).where(
                        Asset.thumb_rel.isnot(None), Asset.trashed.is_(False),
                        Asset.embedding.is_(None))
                    .order_by(Asset.created_at.desc()).limit(8)
                ).scalars().all()
            if not batch:
                time.sleep(15)
                continue
            t0 = time.time()
            _process_batch(batch)
            _refresh_counts()   # 以数据库为准，避免累加漂移
            rate = len(batch) / max(time.time() - t0, 0.1)
            log.info("AI 索引 +%d 张 (%.1f 张/秒)，进度 %d/%d",
                     len(batch), rate, ai_status["image_done"], ai_status["image_total"])
        except Exception as e:  # noqa: BLE001
            ai_status["error"] = str(e)
            log.exception("AI 索引异常，10 秒后重试")
            time.sleep(10)
