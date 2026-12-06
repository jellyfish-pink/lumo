"""媒体文件解析：类型判定、EXIF、视频元数据。

- 照片 EXIF：Pillow + pillow-heif（HEIC）+ exifread（GPS/相机信息更全）
- 视频：优先 ffmpeg（settings.ffmpeg_path 或 PATH 中）；不可用时降级为仅文件级信息
"""
from __future__ import annotations

import logging
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ExifTags

log = logging.getLogger("photovault.media")

try:
    import exifread
    HAS_EXIFREAD = True
except ImportError:  # pragma: no cover
    HAS_EXIFREAD = False

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HAS_HEIF = True
except ImportError:  # pragma: no cover
    HAS_HEIF = False

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tiff", ".tif", ".dng"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".3gp", ".avi", ".mkv", ".webm"}
SCREENSHOT_HINTS = ("screenshot", "screencap", "截屏", "截图")


@dataclass
class MediaInfo:
    kind: str = "other"              # photo | video | screenshot | screenrecord | other
    media_type: str = "photo"        # photo | video（大类，用于照片墙分流）
    width: int | None = None
    height: int | None = None
    orientation: int | None = None
    duration_s: float | None = None
    captured_at: datetime | None = None
    camera_model: str | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    focal_length: float | None = None   # 焦距 mm
    f_number: float | None = None       # 光圈 f 值
    exposure: str | None = None         # 快门 如 1/120、2
    iso: int | None = None
    warnings: list[str] = field(default_factory=list)


def is_photo(path: Path) -> bool:
    return path.suffix.lower() in PHOTO_EXTS


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTS


def detect_kind(path: Path) -> tuple[str, str]:
    """返回 (kind, media_type)。"""
    name_lower = path.name.lower()
    if is_video(path):
        kind = "screenrecord" if "screen" in name_lower else "video"
        return kind, "video"
    if is_photo(path):
        kind = "screenshot" if any(h in name_lower for h in SCREENSHOT_HINTS) else "photo"
        return kind, "photo"
    return "other", "photo"


def _dt_from_exif(value: str) -> datetime | None:
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def _gps_from_exifread(tags: dict) -> tuple[float | None, float | None]:
    """exifread 输出的是比率元组，转十进制度。"""
    def to_deg(val) -> float | None:
        try:
            d, m, s = val
            return float(d) + float(m) / 60 + float(s) / 3600
        except Exception:
            return None

    lat = lon = None
    lat_tag = tags.get("GPS GPSLatitude")
    lat_ref = tags.get("GPS GPSLatitudeRef")
    lon_tag = tags.get("GPS GPSLongitude")
    lon_ref = tags.get("GPS GPSLongitudeRef")
    if lat_tag and lat_ref:
        lat = to_deg(lat_tag.values)
        if lat is not None and "S" in str(lat_ref):
            lat = -lat
    if lon_tag and lon_ref:
        lon = to_deg(lon_tag.values)
        if lon is not None and "W" in str(lon_ref):
            lon = -lon
    return lat, lon


def _ratio_float(val) -> float | None:
    """exifread 的 IfdTag/Ratio/列表转 float。"""
    try:
        # 新版 exifread 返回 IfdTag（数值在其 .values 里，为 Ratio 列表）
        vals = getattr(val, "values", None)
        if vals:
            val = vals[0]
        elif isinstance(val, (list, tuple)):
            val = val[0]
        if hasattr(val, "num") and hasattr(val, "den"):
            v = float(val.num) / float(val.den) if val.den else float(val.num)
        else:
            v = float(val)
        return v if 0 < v < 1e6 else None
    except Exception:
        return None


def _exposure_str(val) -> str | None:
    """快门时间：短于 1s 显示分数（1/120），否则显示秒数。"""
    try:
        vals = getattr(val, "values", None)
        if vals:
            val = vals[0]
        elif isinstance(val, (list, tuple)):
            val = val[0]
        if hasattr(val, "num") and hasattr(val, "den"):
            num, den = float(val.num), float(val.den)
        else:
            v = float(val)
            if v >= 1:
                return f"{v:g}"
            num, den = 1, round(1 / v)
        if den and num / den < 1:
            return f"1/{round(den / num)}"
        return f"{num / den:g}"
    except Exception:
        return None


def parse_photo(path: Path) -> MediaInfo:
    info = MediaInfo()
    try:
        with Image.open(path) as im:
            info.width, info.height = im.size
            exif = im.getexif()
            if exif:
                info.orientation = exif.get(274)  # Orientation
                dt = exif.get(306) or exif.get(36867)  # DateTime / DateTimeOriginal
                if dt:
                    info.captured_at = _dt_from_exif(str(dt))
                model = exif.get(272)  # Model
                if model:
                    info.camera_model = str(model).strip()
    except Exception as e:  # noqa: BLE001
        info.warnings.append(f"pillow 解析失败: {e}")

    if HAS_EXIFREAD:
        try:
            with open(path, "rb") as f:
                tags = exifread.process_file(f, details=False)
            if tags.get("EXIF DateTimeOriginal"):
                info.captured_at = _dt_from_exif(str(tags["EXIF DateTimeOriginal"]))
            if not info.camera_model and tags.get("Image Model"):
                info.camera_model = str(tags["Image Model"]).strip()
            if info.gps_lat is None:
                info.gps_lat, info.gps_lon = _gps_from_exifread(tags)
            # 拍摄参数
            info.focal_length = _ratio_float(tags.get("EXIF FocalLength")) if info.focal_length is None else info.focal_length
            info.f_number = _ratio_float(tags.get("EXIF FNumber")) if info.f_number is None else info.f_number
            if info.exposure is None and tags.get("EXIF ExposureTime"):
                info.exposure = _exposure_str(tags["EXIF ExposureTime"])
            if info.iso is None:
                iso_tag = tags.get("EXIF ISOSpeedRatings") or tags.get("EXIF ISOSpeed") \
                    or tags.get("EXIF ExposureIndex")
                if iso_tag is not None:
                    try:
                        v = iso_tag
                        if getattr(v, "values", None):
                            v = v.values[0]
                        elif isinstance(v, (list, tuple)):
                            v = v[0]
                        if hasattr(v, "num") and hasattr(v, "den"):
                            v = v.num / v.den if v.den else v.num
                        info.iso = int(v)
                    except Exception:
                        pass
        except Exception as e:  # noqa: BLE001
            info.warnings.append(f"exifread 解析失败: {e}")

    kind, media_type = detect_kind(path)
    info.kind, info.media_type = kind, media_type
    return info


# ---------- 视频拍摄时间降级来源（v1.14.6） ----------

# 相机生成的文件名内嵌拍摄时刻（本地时间）：仅当完整匹配相机命名规范才采信，
# 微信/下载等重命名文件（mmexport…）一律不认——那是保存时刻，不是拍摄时刻。
_CAMERA_NAME_RE = re.compile(
    r"^(?:VID|IMG|MVIMG|PXT|MOV|DSC)_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", re.IGNORECASE)


def captured_at_from_camera_name(name: str) -> datetime | None:
    m = _CAMERA_NAME_RE.match(name or "")
    if not m:
        return None
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None
    if not (2000 <= dt.year <= 2100):
        return None
    return dt


def _mvhd_ct(buf: bytes, idx: int) -> int:
    """解析 mvhd box（buf[idx:]）的 creation_time 秒数（1904 起，UTC）。"""
    ver = buf[idx + 4]
    if ver == 0 and len(buf) >= idx + 20:
        ts, ct, mt = struct.unpack(">III", buf[idx + 8:idx + 20])
        return int(ct)
    if ver == 1 and len(buf) >= idx + 28:
        ts, ct, mt = struct.unpack(">IQQ", buf[idx + 8:idx + 28])
        return int(ct)
    return 0


def video_creation_time(path: Path) -> datetime | None:
    """MP4/MOV 容器 mvhd box 的 creation_time，转本地 naive 时间。

    ffprobe 缺失/失败时的零依赖降级。moov 可能后置（DJI 无人机等不在文件头），
    依次扫头 4MB → 尾 2MB → 尾 16MB；结果做 1990-2100 合理区间校验。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None
    ct = 0
    with open(path, "rb") as f:
        buf = f.read(min(4 * 1024 * 1024, size))
        idx = buf.find(b"mvhd")
        if idx >= 0:
            ct = _mvhd_ct(buf, idx)
        if ct == 0:
            for tail_mb in (2, 16):
                n = min(tail_mb * 1024 * 1024, size)
                f.seek(size - n)
                buf = f.read(n)
                idx = buf.find(b"mvhd")
                if idx >= 0:
                    ct = _mvhd_ct(buf, idx)
                    if ct:
                        break
    if ct <= 0:
        return None
    utc = datetime(1904, 1, 1) + timedelta(seconds=ct)
    if not (1990 <= utc.year <= 2100):
        return None
    # 与照片 EXIF 口径一致：本地时区 naive
    return utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def parse_video(path: Path) -> MediaInfo:
    info = MediaInfo()
    kind, media_type = detect_kind(path)
    info.kind, info.media_type = kind, media_type

    ffprobe = _find_ffprobe()
    if ffprobe:
        try:
            out = subprocess.run(
                [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                capture_output=True, text=True, timeout=30,
            )
            import json
            data = json.loads(out.stdout)
            fmt = data.get("format", {})
            if fmt.get("duration"):
                info.duration_s = float(fmt["duration"])
            tags = fmt.get("tags", {})
            if tags.get("creation_time"):
                try:
                    info.captured_at = datetime.fromisoformat(tags["creation_time"].replace("Z", "+00:00"))
                except ValueError:
                    pass
            for stream in data.get("streams", []):
                if stream.get("codec_type") == "video":
                    info.width = stream.get("width")
                    info.height = stream.get("height")
                    if stream.get("tags", {}).get("creation_time"):
                        try:
                            info.captured_at = datetime.fromisoformat(
                                stream["tags"]["creation_time"].replace("Z", "+00:00"))
                        except ValueError:
                            pass
                    break
        except Exception as e:  # noqa: BLE001
            info.warnings.append(f"ffprobe 解析失败: {e}")
    else:
        info.warnings.append("未找到 ffprobe，视频元数据降级为文件级信息")

    # 降级：MP4/MOV 容器直接读 mvhd box 的时长（无 ffmpeg 也能拿到）
    if info.duration_s is None and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".3gp"}:
        info.duration_s = _duration_from_mp4_box(path)
    # v1.14.6 降级：ffprobe 不可用或没给 creation_time 时，直接解析 mvhd box 取拍摄时间
    if info.captured_at is None and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".3gp"}:
        try:
            info.captured_at = video_creation_time(path)
        except Exception as e:  # noqa: BLE001
            log.warning("mvhd creation_time 解析失败 %s: %s", path.name, e)
    # 降级：AVI 容器读 avih/strh 的时长
    if info.duration_s is None and path.suffix.lower() == ".avi":
        info.duration_s = _duration_from_avi(path)

    return info


def _duration_from_mp4_box(path: Path) -> float | None:
    """无 ffmpeg 时的降级方案：解析 MP4/MOV 容器的 mvhd box 取总时长（秒）。

    mvhd 通常在文件头部，最多扫描前 4MB + 末尾 1MB； timescale/duration 均为无符号大端。
    """
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(4 * 1024 * 1024)
            if size > len(head):  # 头部没找到再看尾部（部分封装 moov 在尾部）
                f.seek(max(0, size - 1024 * 1024))
                head = head + f.read()
        idx = head.find(b"mvhd")
        if idx < 0 or idx + 24 > len(head):
            return None
        p = idx + 4
        version = head[p]
        if version == 1:
            # v1: 8B creation + 8B modification + 4B timescale + 8B duration
            timescale = int.from_bytes(head[p + 20:p + 24], "big")
            duration = int.from_bytes(head[p + 24:p + 32], "big")
        else:
            # v0: 4B creation + 4B modification + 4B timescale + 4B duration
            timescale = int.from_bytes(head[p + 12:p + 16], "big")
            duration = int.from_bytes(head[p + 16:p + 20], "big")
        if timescale <= 0:
            return None
        dur = duration / timescale
        return dur if 0 < dur < 24 * 3600 * 7 else None
    except Exception:
        return None


def _duration_from_avi(path: Path) -> float | None:
    """无 ffmpeg 时解析 AVI (RIFF) 容器时长（秒）：avih 的每帧微秒数 × 总帧数。"""
    try:
        with open(path, "rb") as f:
            head = f.read(1024 * 1024)
        idx = head.find(b"avih")
        if idx >= 0 and idx + 4 + 20 <= len(head):
            p = idx + 4
            usec_per_frame = int.from_bytes(head[p:p + 4], "little")
            total_frames = int.from_bytes(head[p + 16:p + 20], "little")
            if usec_per_frame > 0 and total_frames > 0:
                dur = usec_per_frame * total_frames / 1e6
                if 0 < dur < 24 * 3600 * 7:
                    return dur
        # 兜底：strh 的 dwLength × dwScale / dwRate
        i2 = head.find(b"strh")
        if i2 >= 0 and i2 + 4 + 36 <= len(head):
            q = i2 + 4
            scale = int.from_bytes(head[q + 20:q + 24], "little")
            rate = int.from_bytes(head[q + 24:q + 28], "little")
            length = int.from_bytes(head[q + 32:q + 36], "little")
            if scale > 0 and rate > 0 and length > 0:
                dur = length * scale / rate
                if 0 < dur < 24 * 3600 * 7:
                    return dur
        return None
    except Exception:
        return None


def _find_ffprobe() -> str | None:
    from .config import settings
    if settings.ffmpeg_path:
        p = Path(settings.ffmpeg_path) / "ffprobe.exe" if (Path(settings.ffmpeg_path).is_dir()) else Path(settings.ffmpeg_path)
        if p.exists():
            return str(p)
    return shutil.which("ffprobe")


def parse_media(path: Path) -> MediaInfo:
    if is_video(path):
        return parse_video(path)
    if is_photo(path):
        return parse_photo(path)
    return MediaInfo(kind="other", media_type="other")
