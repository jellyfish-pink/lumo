"""PhotoVault 服务端配置。

所有路径/端口均可通过环境变量覆盖（前缀 PHOTOVAULT_）。
"""
from __future__ import annotations

import sys
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _resolve_root() -> Path:
    """定位程序根目录。

    - 源码运行：photovault 包的上级目录（server/）
    - PyInstaller 打包：exe 所在目录（static/models/data 都与 exe 同级，绿色便携）
    """
    if getattr(sys, "frozen", False):  # 打包运行
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_ROOT = _resolve_root()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PHOTOVAULT_", env_file=str(APP_ROOT / ".env"), extra="ignore"
    )

    # 服务监听
    host: str = "0.0.0.0"
    port: int = 8765

    # 数据根目录（原片 / 缩略图 / 数据库 都在其下）
    data_dir: Path = APP_ROOT / "data"

    # Web 管理界面登录密码（v1 简单口令，后续可换账号体系）
    admin_password: str = "photovault"

    # 缩略图尺寸
    thumb_small: int = 256
    thumb_large: int = 1024

    # 回收站保留天数
    trash_days: int = 30

    # 视频封面抽帧用的 ffmpeg（可选，找不到则降级为图标封面）
    ffmpeg_path: str | None = None

    # 地图 API Key（可选，用于在线逆地理增强）
    map_api_key: str | None = None

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    @property
    def trash_dir(self) -> Path:
        return self.data_dir / "trash"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lumo.db"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.originals_dir, self.thumbs_dir, self.trash_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
