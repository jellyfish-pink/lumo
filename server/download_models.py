"""手动下载 AI 模型（自动下载失败时的备用方式）。

用法：
    python download_models.py            # 下载全部缺失模型
    python download_models.py --list     # 只列出将要下载的文件和地址

自导出的 Chinese-CLIP 模型默认从项目 GitHub Release 下载，
可用环境变量 PHOTOVAULT_MODEL_BASE 覆盖，例如：
    set PHOTOVAULT_MODEL_BASE=https://github.com/<owner>/lumo/releases/download/models-v1/
"""
from __future__ import annotations

import argparse
import os

from photovault.model_dl import _MODEL_SPECS, _url_for, ensure_models
from photovault.ai import MODELS_DIR


def main() -> int:
    parser = argparse.ArgumentParser(description="手动下载 Lumo AI 模型")
    parser.add_argument("--list", action="store_true", help="只列出下载清单")
    args = parser.parse_args()

    missing = [n for n in _MODEL_SPECS if not (MODELS_DIR / n).exists()]
    if not missing:
        print("模型齐全，无需下载。目录:", MODELS_DIR)
        return 0
    print(f"缺 {len(missing)} 个模型文件（目标目录 {MODELS_DIR}）：")
    for n in missing:
        print(f"  {n}\n    ← {_url_for(n)}")
    if args.list:
        return 0
    print("开始下载…")
    result = ensure_models(background=False)
    if result["error"]:
        print("部分失败:", result["error"])
        print("提示：可设 PHOTOVAULT_MODEL_BASE 指向其他 Release 地址后重试。")
        return 1
    print(f"完成 {result['done']}/{result['total']}，重启 Lumo 后 AI 功能生效。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
