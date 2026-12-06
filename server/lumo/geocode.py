"""逆地理编码（GPS → 地名）。

离线优先：内置 GeoNames 全球城市库（models/geo/cities.tsv，含中文名），
不出网即可把 GPS 解析到城市级；在线 Nominatim 仅作补充回退。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .config import APP_ROOT, settings

_CACHE_FILE = "geocache8.json"   # v8：国内改行政区划边界判定（DataV 三级链路），旧缓存不兼容

# ISO 3166-1 alpha-2 → 中文名（含常用地区）
COUNTRY_ZH = {
    "CN": "中国", "JP": "日本", "KR": "韩国", "KP": "朝鲜", "MN": "蒙古",
    "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾",
    "TH": "泰国", "VN": "越南", "SG": "新加坡", "MY": "马来西亚", "ID": "印度尼西亚",
    "PH": "菲律宾", "KH": "柬埔寨", "LA": "老挝", "MM": "缅甸", "BN": "文莱",
    "IN": "印度", "NP": "尼泊尔", "LK": "斯里兰卡", "BD": "孟加拉国", "PK": "巴基斯坦",
    "BT": "不丹", "MV": "马尔代夫", "AF": "阿富汗", "KZ": "哈萨克斯坦", "UZ": "乌兹别克斯坦",
    "KG": "吉尔吉斯斯坦", "TJ": "塔吉克斯坦", "TM": "土库曼斯坦", "GE": "格鲁吉亚",
    "AZ": "阿塞拜疆", "AM": "亚美尼亚", "IR": "伊朗", "IQ": "伊拉克", "SY": "叙利亚",
    "LB": "黎巴嫩", "JO": "约旦", "IL": "以色列", "PS": "巴勒斯坦", "SA": "沙特阿拉伯",
    "AE": "阿联酋", "QA": "卡塔尔", "KW": "科威特", "BH": "巴林", "OM": "阿曼", "YE": "也门",
    "TR": "土耳其", "CY": "塞浦路斯",
    "EG": "埃及", "LY": "利比亚", "TN": "突尼斯", "DZ": "阿尔及利亚", "MA": "摩洛哥",
    "SD": "苏丹", "SS": "南苏丹", "ET": "埃塞俄比亚", "ER": "厄立特里亚", "DJ": "吉布提",
    "SO": "索马里", "KE": "肯尼亚", "TZ": "坦桑尼亚", "UG": "乌干达", "RW": "卢旺达",
    "BI": "布隆迪", "CD": "刚果（金）", "CG": "刚果（布）", "CF": "中非", "CM": "喀麦隆",
    "NG": "尼日利亚", "GH": "加纳", "CI": "科特迪瓦", "SN": "塞内加尔", "ML": "马里",
    "BF": "布基纳法索", "NE": "尼日尔", "TD": "乍得", "GA": "加蓬", "AO": "安哥拉",
    "ZM": "赞比亚", "ZW": "津巴布韦", "MZ": "莫桑比克", "MW": "马拉维", "BW": "博茨瓦纳",
    "NA": "纳米比亚", "ZA": "南非", "LS": "莱索托", "SZ": "斯威士兰", "MG": "马达加斯加",
    "MU": "毛里求斯", "SC": "塞舌尔", "GM": "冈比亚", "GN": "几内亚", "SL": "塞拉利昂",
    "LR": "利比里亚", "TG": "多哥", "BJ": "贝宁", "MR": "毛里塔尼亚",
    "RU": "俄罗斯", "UA": "乌克兰", "BY": "白俄罗斯", "PL": "波兰", "CZ": "捷克",
    "SK": "斯洛伐克", "HU": "匈牙利", "RO": "罗马尼亚", "BG": "保加利亚", "RS": "塞尔维亚",
    "HR": "克罗地亚", "SI": "斯洛文尼亚", "BA": "波黑", "ME": "黑山", "MK": "北马其顿",
    "AL": "阿尔巴尼亚", "GR": "希腊", "IT": "意大利", "ES": "西班牙", "PT": "葡萄牙",
    "FR": "法国", "DE": "德国", "AT": "奥地利", "CH": "瑞士", "BE": "比利时",
    "NL": "荷兰", "LU": "卢森堡", "DK": "丹麦", "SE": "瑞典", "NO": "挪威",
    "FI": "芬兰", "IS": "冰岛", "IE": "爱尔兰", "GB": "英国", "MT": "马耳他",
    "EE": "爱沙尼亚", "LV": "拉脱维亚", "LT": "立陶宛", "MD": "摩尔多瓦",
    "US": "美国", "CA": "加拿大", "MX": "墨西哥", "GT": "危地马拉", "CU": "古巴",
    "JM": "牙买加", "HT": "海地", "DO": "多米尼加", "PA": "巴拿马", "CR": "哥斯达黎加",
    "HN": "洪都拉斯", "NI": "尼加拉瓜", "SV": "萨尔瓦多", "BZ": "伯利兹", "BS": "巴哈马",
    "BB": "巴巴多斯", "TT": "特立尼达和多巴哥",
    "BR": "巴西", "AR": "阿根廷", "CL": "智利", "PE": "秘鲁", "CO": "哥伦比亚",
    "VE": "委内瑞拉", "EC": "厄瓜多尔", "BO": "玻利维亚", "PY": "巴拉圭", "UY": "乌拉圭",
    "GY": "圭亚那", "SR": "苏里南",
    "AU": "澳大利亚", "NZ": "新西兰", "FJ": "斐济", "PG": "巴布亚新几内亚",
    "WS": "萨摩亚", "TO": "汤加", "VU": "瓦努阿图", "SB": "所罗门群岛",
    "GL": "格陵兰", "FO": "法罗群岛", "PR": "波多黎各",
}
_cache: dict[str, dict] | None = None

# ---- 离线城市库 ----
_CITIES_FILE = APP_ROOT / "models" / "geo" / "cities.tsv"
_geo_lock = False  # 简单标志，避免重复加载
_geo: dict | None = None


def _load_geo() -> dict | None:
    """加载离线城市库（lat/lon 转 radians 预计算，供 numpy 向量化最近邻）。

    TSV 列：en \t zh \t lat \t lon \t pop \t parent（上一级区划显示名）\t country（ISO 两位码）。
    """
    global _geo, _geo_lock
    if _geo is not None:
        return _geo
    if _geo_lock:
        return None
    _geo_lock = True
    try:
        p = _CITIES_FILE
        if not p.exists():
            return None
        names, names_zh, parents, pops, countries = [], [], [], [], []
        lats, lons = [], []
        with open(p, encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 5:
                    continue
                en, zh, lat, lon, pop = parts[:5]
                parent = parts[5].strip() if len(parts) > 5 else ""
                cc = parts[6].strip() if len(parts) > 6 else ""
                try:
                    lats.append(float(lat)); lons.append(float(lon))
                except ValueError:
                    continue
                # 过滤日文假名/韩文谚文写法（仅保留真汉字中文名）
                if any("\u3040" <= c <= "\u30ff" or "\uac00" <= c <= "\ud7af" for c in zh):
                    zh = ""
                names.append(en); names_zh.append(zh)
                parents.append(parent); pops.append(int(pop)); countries.append(cc)
        lat_r = np.radians(np.asarray(lats, dtype=np.float32))
        lon_r = np.radians(np.asarray(lons, dtype=np.float32))
        _geo = {
            "lat": lat_r, "lon": lon_r,
            "names": names, "names_zh": names_zh, "parents": parents,
            "countries": countries,
            "pops": np.asarray(pops, dtype=np.int64),
        }
    except Exception:  # noqa: BLE001
        _geo = None
    finally:
        _geo_lock = False
    return _geo


def _locate_cn(lat: float, lon: float) -> dict | None:
    """国内行政区划边界判定（DataV 三级链路）；未命中返回 None 走最近邻兜底。"""
    try:
        from . import adm_cn
    except Exception:  # noqa: BLE001
        return None
    hit = adm_cn.locate(lat, lon)
    if not hit:
        return None
    return {
        "country": "中国",
        "admin": hit["admin"],
        "city": hit["city"],
        "poi": None,
        "_source": "adm_cn",
    }


def _nearest_city(lat: float, lon: float) -> dict | None:
    """最近城市匹配；大城略优先（50km 内有 10 万+ 人口城市则用它）。"""
    g = _load_geo()
    if g is None:
        return None
    lat_r, lon_r = math.radians(lat), math.radians(lon)
    # 向量化 haversine（近似：球面距离）
    dlat = g["lat"] - lat_r
    dlon = g["lon"] - lon_r
    a = np.sin(dlat / 2) ** 2 + np.cos(lat_r) * np.cos(g["lat"]) * np.sin(dlon / 2) ** 2
    dist = 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))  # km
    i_near = int(np.argmin(dist))
    d_near = float(dist[i_near])

    # 就近优先：最近条目本身就是十万级以上城市 → 直接用（如兖州 0.1km 内有
    # Yanzhou 条目，不能让 21km 外的百万级邹城抢走；层级归组交给 parent）。
    # 最近的是小村镇时，才在 30km 内找大城市兜底（上海郊区村庄→上海市）。
    if g["pops"][i_near] >= 100_000:
        idx, d_use = i_near, d_near
    else:
        for min_pop in (1_000_000, 100_000):
            majors = np.where((g["pops"] >= min_pop) & (dist <= 30))[0]
            if len(majors):
                j = int(majors[np.argmin(dist[majors])])
                idx, d_use = j, float(dist[j])
                break
        else:
            idx, d_use = i_near, d_near
    if d_use > 80:  # 80km 内没有任何城市 → 视为野外/海上，处理失败
        return None

    zh = g["names_zh"][idx]
    parent = g["parents"][idx] or None
    if zh:
        name = zh
    elif parent:
        # 中文名缺失（GeoNames alternatenames 无汉字，如兖州）：
        # 用上一级区划名作显示（兖州→济宁市），比英文音译更符合使用习惯
        name = parent[:-1] if parent.endswith("市") else parent
    else:
        name = g["names"][idx]
    if parent and parent == name:
        parent = None   # 父级与自己同名（如 Giza），避免自己挂自己
    cc = g["countries"][idx]
    return {
        "country": COUNTRY_ZH.get(cc, cc or None),
        "admin": parent,
        "city": name,
        "poi": None,
        "_source": "offline",
    }


def _load_cache() -> dict[str, dict]:
    global _cache
    if _cache is None:
        p = settings.data_dir / _CACHE_FILE
        if p.exists():
            try:
                _cache = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                _cache = {}
        else:
            _cache = {}
    return _cache


def _save_cache() -> None:
    if _cache is None:
        return
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / _CACHE_FILE).write_text(
        json.dumps(_cache, ensure_ascii=False), encoding="utf-8"
    )


def _cache_key(lat: float, lon: float) -> str:
    """约 1km 网格化，避免缓存爆炸。"""
    return f"{round(lat, 2)},{round(lon, 2)}"


def reverse(lat: float | None, lon: float | None) -> dict | None:
    """返回 {country, admin, city, poi}，无结果返回 None。离线优先。"""
    if lat is None or lon is None:
        return None
    key = _cache_key(lat, lon)
    cache = _load_cache()
    if key in cache:
        return cache[key]

    result = _locate_cn(lat, lon)
    if result is None:
        result = _nearest_city(lat, lon)
    if result is None:
        result = _reverse_online(lat, lon)  # 离线没命中再试在线（可选）
    if result:
        cache[key] = result
        _save_cache()
    return result


def _reverse_online(lat: float, lon: float) -> dict | None:
    """可选在线逆地理（Nominatim 免费服务，需联网；国内网络常不可达，仅兜底）。"""
    try:
        import urllib.request

        url = (
            "https://nominatim.openstreetmap.org/reverse"
            f"?lat={lat}&lon={lon}&format=jsonv2&accept-language=zh-CN&zoom=14"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Lumo/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        addr = data.get("address", {})
        return {
            "country": addr.get("country"),
            "admin": addr.get("state") or addr.get("province"),
            "city": addr.get("city") or addr.get("town") or addr.get("county"),
            "poi": None,
        }
    except Exception:  # noqa: BLE001
        return None


def geo_status() -> dict:
    """设置页/诊断用：离线城市库是否可用。"""
    g = _load_geo()
    return {"offline_ready": g is not None, "cities": len(g["names"]) if g else 0}
