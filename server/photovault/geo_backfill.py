"""地点补算（后台线程，启动时自动跑一轮）。

两遍扫描：
1. gps 为空且原文件在 → 重新解析 EXIF（修复旧版本可能漏提取的情况）
2. 有 gps 但 place_city 为空 → 离线逆地理编码补城市名

全部短事务分批提交，可与导入/人物索引安全并发（WAL）。
"""
from __future__ import annotations

import logging
import threading
import time

from sqlalchemy import select, or_

from .db import get_session
from .geocode import _locate_cn, _nearest_city, reverse
from .media import parse_photo
from .models import Asset, Setting
from .trash import resolve_stored

log = logging.getLogger("photovault.geo")

_status = {"running": False, "done": True, "total": 0, "processed": 0,
           "gps_recovered": 0, "geo_filled": 0, "refreshed": 0, "error": None}
_started_once = False
_lock = threading.Lock()

BATCH = 50
_FP_KEY = "geo_refresh_fingerprint"   # 城市库版本指纹，变了才全量刷新地点标注


def _tsv_fingerprint() -> str:
    from .geocode import _CITIES_FILE
    try:
        st = _CITIES_FILE.stat()
        return f"v9-{st.st_size}-{int(st.st_mtime)}"   # v9：刷新改走边界判定（_locate_cn），旧缓存不兼容
    except OSError:
        return ""


def status() -> dict:
    return dict(_status)


def start_backfill() -> None:
    """启动一轮地点补算（已跑过则跳过；手动可重复调用前先看 status）。"""
    global _started_once
    with _lock:
        if _status["running"]:
            return
        _started_once = True
    threading.Thread(target=_run, name="pv-geo-backfill", daemon=True).start()


def _run() -> None:
    if _status["running"]:
        return
    _status.update(running=True, done=False, total=0, processed=0,
                   gps_recovered=0, geo_filled=0, refreshed=0, error=None)
    try:
        _pass_gps()
        _pass_geo()
        _pass_refresh()
        log.info("地点补算完成：恢复 GPS %d 张，补城市 %d 张，刷新标注 %d 张",
                 _status["gps_recovered"], _status["geo_filled"], _status["refreshed"])
    except Exception as e:  # noqa: BLE001
        _status["error"] = str(e)
        log.exception("地点补算异常")
    finally:
        _status.update(running=False, done=True)


def _pass_gps() -> None:
    """一遍：gps 为空的资产重解析 EXIF。"""
    with get_session() as db:
        ids = [r[0] for r in db.execute(
            select(Asset.id).where(Asset.gps_lat.is_(None), Asset.trashed.is_(False))
        ).all()]
    _status["total"] += len(ids)
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        with get_session() as db:
            for aid in chunk:
                a = db.get(Asset, aid)
                if a is None or a.gps_lat is not None:
                    continue
                try:
                    src = resolve_stored(a.stored_path)
                    if not src.exists():
                        continue
                    info = parse_photo(src)
                    if info.gps_lat is not None:
                        a.gps_lat = info.gps_lat
                        a.gps_lon = info.gps_lon
                        _status["gps_recovered"] += 1
                except Exception:  # noqa: BLE001
                    continue
        time.sleep(0.05)  # 让一让其他写操作
        _status["processed"] = i + len(chunk)


def _pass_geo() -> None:
    """二遍：有 GPS 无城市的资产做离线逆地理。"""
    with get_session() as db:
        rows = db.execute(
            select(Asset.id, Asset.gps_lat, Asset.gps_lon).where(
                Asset.gps_lat.is_not(None), Asset.place_city.is_(None),
                or_(Asset.place_manual.is_(None), Asset.place_manual.is_(False)),
                Asset.trashed.is_(False))
        ).all()
    _status["total"] = len(rows)
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        results = []
        for aid, lat, lon in chunk:
            place = reverse(lat, lon)
            if place and place.get("city"):
                results.append((aid, place.get("country"), place.get("admin"), place["city"]))
        _status["processed"] = min(i + len(chunk), len(rows))
        if results:
            with get_session() as db:
                for aid, country, admin, city in results:
                    a = db.get(Asset, aid)
                    if a is None:
                        continue
                    a.place_country = country
                    if admin and not a.place_admin:
                        a.place_admin = admin
                    a.place_city = city
                    _status["geo_filled"] += 1
        time.sleep(0.05)
    _status["processed"] = len(rows)


def _pass_refresh() -> None:
    """三遍：城市库/边界库版本变化时，用当前离线库刷新全部已有标注（城市名+上一级区划）。

    国内优先边界判定（_locate_cn），未命中回退最近邻；不触发在线兜底；逐文件短事务。
    """
    fp = _tsv_fingerprint()
    if not fp:
        return
    with get_session() as db:
        saved = db.get(Setting, _FP_KEY)
        if saved is not None and saved.value == fp:
            return
        rows = db.execute(
            select(Asset.id, Asset.gps_lat, Asset.gps_lon, Asset.place_city,
                   Asset.place_admin, Asset.place_country)
            .where(Asset.gps_lat.is_not(None),
                   or_(Asset.place_manual.is_(None), Asset.place_manual.is_(False)),
                   Asset.trashed.is_(False))
        ).all()
    _status["total"] += len(rows)
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        results = []
        for aid, lat, lon, old_city, old_admin, old_country in chunk:
            try:
                r = _locate_cn(lat, lon) or _nearest_city(lat, lon)
            except Exception:  # noqa: BLE001
                continue
            if not r or not r.get("city"):
                continue
            if (r["city"] != old_city or (r.get("admin") or None) != (old_admin or None)
                    or (r.get("country") or None) != (old_country or None)):
                results.append((aid, r["city"], r.get("admin"), r.get("country")))
        if results:
            with get_session() as db:
                for aid, city, admin, country in results:
                    a = db.get(Asset, aid)
                    if a is None:
                        continue
                    a.place_city = city
                    a.place_admin = admin or None
                    a.place_country = country
                    _status["refreshed"] += 1
        time.sleep(0.05)
        _status["processed"] = min(i + len(chunk), len(rows))
    with get_session() as db:
        db.merge(Setting(key=_FP_KEY, value=fp))
    log.info("城市库版本更新，全量刷新地点标注完成")
