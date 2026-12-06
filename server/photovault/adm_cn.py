"""国内行政区划边界判定（离线）。

数据 models/geo/adm_cn.json：DataV GeoAtlas 省/市/区县三级边界（简化版），
每个叶子（区县/县级市/无区县地级市）记录完整链路 {p:省, a:上一级, n:本级名} 与多边形。
判定为纯 Python 射线法（even-odd 点在多边形内）+ 1° 网格 bbox 索引，无第三方依赖。
"""
from __future__ import annotations

import json

from .config import APP_ROOT

_ADM_FILE = APP_ROOT / "models" / "geo" / "adm_cn.json"
_CELL = 1.0

_data: list | None = None
_index: dict | None = None


def _load() -> bool:
    global _data, _index
    if _data is not None:
        return bool(_index)
    _data, _index = [], {}
    try:
        payload = json.loads(_ADM_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    items = payload.get("items", [])
    index: dict = {}
    for idx, it in enumerate(items):
        for poly in it.get("g", []):
            outer = poly[0]
            if len(outer) < 4:
                continue
            xs = [pt[0] for pt in outer]
            ys = [pt[1] for pt in outer]
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            for cx in range(int(x0 // _CELL), int(x1 // _CELL) + 1):
                for cy in range(int(y0 // _CELL), int(y1 // _CELL) + 1):
                    index.setdefault((cx, cy), []).append((idx, poly))
    _data = items
    _index = index
    return True


def _in_ring(x: float, y: float, ring) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y):
            t = (y - yi) / (yj - yi)
            if x < xi + t * (xj - xi):
                inside = not inside
        j = i
    return inside


def _in_poly(x: float, y: float, poly) -> bool:
    if not _in_ring(x, y, poly[0]):
        return False
    for hole in poly[1:]:
        if _in_ring(x, y, hole):
            return False
    return True


def ready() -> bool:
    return _load()


def locate(lat: float, lon: float) -> dict | None:
    """国内边界判定。命中返回 {province, admin, city}；未命中或海外返回 None。"""
    if lat is None or lon is None:
        return None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    # 粗 bbox（含南海诸岛）；港澳台数据未收录，自然落空走 GeoNames
    if not (3.0 <= lat <= 54.0 and 73.0 <= lon <= 136.0):
        return None
    if not _load() or not _index:
        return None
    x, y = lon, lat
    cands = _index.get((int(x // _CELL), int(y // _CELL)))
    if not cands:
        return None
    for idx, poly in cands:
        if _in_poly(x, y, poly):
            it = _data[idx]
            return {"province": it["p"], "admin": it["a"], "city": it["n"]}
    return None
