"""AI 模型缺失时的自动下载（开源发行版用）。

背景：开源仓库只含代码，AI 模型文件不随 git 分发（体积 + 许可来源分离）。
服务端启动时后台检测 models/ai 下的文件，缺失则自动下载：

- YuNet / SFace 来自 OpenCV Zoo 官方仓库（Apache-2.0）
- Chinese-CLIP 合并双塔模型（自导出 ONNX）与 tokenizer 来自项目
  GitHub Release（用环境变量 PHOTOVAULT_MODEL_BASE 可覆盖下载地址）

下载失败不影响启动与照片库基本功能，只影响 AI 搜索/人脸功能，
文件补齐后下次重启生效。幂等：文件已存在直接跳过。
"""
from __future__ import annotations

import logging
import os
import threading
import urllib.request
from pathlib import Path

from .ai import MODELS_DIR

log = logging.getLogger("photovault.model_dl")

OPENCV_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
# 注意用 github.com/.../raw/（自动跟随 LFS 重定向拿到真模型）；
# raw.githubusercontent.com 只会返回 LFS 指针文本。
# Chinese-CLIP 等自导出模型放项目 Release；发布时替换为实际地址，
# 或用环境变量 PHOTOVAULT_MODEL_BASE 覆盖。
_DEFAULT_RELEASE_BASE = "https://github.com/lumo-app/lumo/releases/download/models-v1/"

_MODEL_SPECS: dict[str, str] = {
    # OpenCV Zoo 官方（Apache-2.0），下载后重命名为本地约定名
    "face_detection_yunet.onnx":
        f"{OPENCV_ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface.onnx":
        f"{OPENCV_ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    # 项目 Release 资产
    "ccip_text.onnx": "{base}ccip_text.onnx",
    "ccip_tokenizer.json": "{base}ccip_tokenizer.json",
}

_status = {"running": False, "done": 0, "total": 0, "error": ""}


def status() -> dict:
    return dict(_status)


def _url_for(name: str) -> str:
    tpl = _MODEL_SPECS[name]
    base = os.environ.get("PHOTOVAULT_MODEL_BASE", _DEFAULT_RELEASE_BASE)
    return tpl.format(base=base) if "{base}" in tpl else tpl


def _download(name: str, dest: Path) -> None:
    url = _url_for(name)
    tmp = dest.with_suffix(dest.suffix + ".part")
    log.info("模型下载: %s ← %s", name, url)
    req = urllib.request.Request(url, headers={"User-Agent": "Lumo/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    size = tmp.stat().st_size
    if size < 10240:   # 明显不是模型文件（LFS 指针/404 页面都在 10KB 以内）
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载内容异常（{size} 字节，可能是 LFS 指针或 404 页面），"
                           f"可用环境变量 PHOTOVAULT_MODEL_BASE 指定其他下载地址")
    tmp.replace(dest)
    log.info("模型就绪: %s（%d 字节）", name, dest.stat().st_size)


def ensure_models(background: bool = True) -> dict:
    """缺失模型补下载。background=True 时起后台线程，立即返回当前状态。"""
    missing = [n for n in _MODEL_SPECS if not (MODELS_DIR / n).exists()]
    _status["total"] = len(missing)
    _status["done"] = 0
    if not missing:
        return _status
    if background:
        if not _status["running"]:
            _status["running"] = True
            threading.Thread(target=_run, daemon=True, name="model-download").start()
        return _status
    return _run(missing)


def _run(missing: list[str] | None = None) -> dict:
    missing = missing if missing is not None else [
        n for n in _MODEL_SPECS if not (MODELS_DIR / n).exists()]
    _status["running"] = True
    _status["error"] = ""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for name in missing:
        try:
            _download(name, MODELS_DIR / name)
            _status["done"] += 1
        except Exception as e:  # noqa: BLE001
            _status["error"] = f"{name}: {e}"
            log.warning("模型下载失败 %s: %s（AI 功能不可用，照片库不受影响）", name, e)
    _status["running"] = False
    return _status
