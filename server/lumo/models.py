"""SQLite 数据模型（SQLAlchemy 2.0）。

设计要点：
- Asset 是核心实体：照片/视频/截图统一建模，kind 区分。
- 分类全部走 Tag / Album（虚拟相册），不改文件位置。
- content_hash 用于跨设备/重复备份去重；同库内允许多个 Asset 指向同一物理文件（引用计数语义）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Device(Base):
    """已配对的手机/电脑等设备。"""

    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128), default="未命名设备")
    platform: Mapped[str] = mapped_column(String(32), default="android")
    token_hash: Mapped[str] = mapped_column(String(64), index=True)
    paired_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Asset(Base):
    """一个媒体文件（照片/视频/截图）。"""

    __tablename__ = "assets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(16), default="photo")  # photo|video|screenshot|screenrecord|other
    original_name: Mapped[str] = mapped_column(String(256))
    stored_path: Mapped[str] = mapped_column(Text)  # 相对 originals 的路径；原地索引时为绝对路径
    thumb_rel: Mapped[str | None] = mapped_column(String(256), nullable=True)  # 缩略图相对命名（thumbnails/ 下）
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(Integer, default=0)

    # 媒体信息
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    orientation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)  # 仅视频

    # EXIF
    captured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    camera_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    gps_lat: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    gps_lon: Mapped[float | None] = mapped_column(Float, nullable=True)

    # 来源
    source: Mapped[str] = mapped_column(String(16), default="sync")  # sync|import
    device_id: Mapped[str | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    import_folder_id: Mapped[str | None] = mapped_column(ForeignKey("import_folders.id"), nullable=True)

    # 地点分类结果（离线/在线逆地理编码后写入）
    place_country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    place_admin: Mapped[str | None] = mapped_column(String(128), nullable=True)  # 省/州
    place_city: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    place_poi: Mapped[str | None] = mapped_column(String(128), nullable=True)  # 景点/POI
    place_manual: Mapped[bool] = mapped_column(Boolean, default=False)  # 用户手动修正过地点，自动刷新不再覆盖

    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # 进回收站的时间
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)   # 收藏 ❤
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)     # 隐藏（时间线默认不显示）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # 媒体类型: photo | video
    media_type: Mapped[str] = mapped_column(String(16), default="photo", index=True)

    # EXIF 拍摄参数（照片详情面板展示；旧资产详情时实时解析兜底）
    focal_length: Mapped[float | None] = mapped_column(Float, nullable=True)      # 焦距 mm
    f_number: Mapped[float | None] = mapped_column(Float, nullable=True)          # 光圈 f 值
    exposure: Mapped[str | None] = mapped_column(String(16), nullable=True)       # 快门 如 1/120
    iso: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # AI：CLIP 图像语义向量（512 维 float32，用于"食物/狗"等自然语言搜索）
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class Album(Base):
    """相册：manual=手动建，auto_city / auto_poi = 按地点自动聚合，smart = AI 规则（v1.1）。"""

    __tablename__ = "albums"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(16), default="manual")
    rule: Mapped[str | None] = mapped_column(Text, nullable=True)  # smart 相册规则 JSON
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AlbumItem(Base):
    __tablename__ = "album_items"
    __table_args__ = (UniqueConstraint("album_id", "asset_id", name="uq_album_asset"),)

    album_id: Mapped[str] = mapped_column(ForeignKey("albums.id"), primary_key=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), primary_key=True)


class Tag(Base):
    """分类标签：media_type/城市/相机/AI 标签统一存这里。"""

    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("asset_id", "name", name="uq_asset_tag"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(16), default="system")  # system|exif|ai|manual


class ImportFolder(Base):
    """手动指定的历史文件夹。"""

    __tablename__ = "import_folders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    path: Mapped[str] = mapped_column(Text, unique=True)
    mode: Mapped[str] = mapped_column(String(16), default="in_place")  # in_place|adopt
    watch: Mapped[bool] = mapped_column(Boolean, default=False)  # 目录监听（v1.2）
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DeletedHash(Base):
    """备份墓碑：PC 上已删除的内容哈希，防止手机下次备份重新上传。

    - 进回收站即打碑（用户拍板）；从回收站还原时撤碑
    - 对账发现 originals 缺文件（资源管理器直接删）也打碑
    - 只按内容哈希记录，文件改名/换目录同样拦截
    """

    __tablename__ = "deleted_hashes"

    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    deleted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    source: Mapped[str] = mapped_column(String(16), default="trash")  # trash|purge|reconcile|import_prune|file_delete


class PairingCode(Base):
    """一次性配对码。"""

    __tablename__ = "pairing_codes"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Setting(Base):
    """键值配置（不适宜放文件的动态状态）。"""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Person(Base):
    """人脸聚类出的一个人（可由用户命名）。"""

    __tablename__ = "persons"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), default="未命名")
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Face(Base):
    """一张照片里检测到的一张人脸。

    bbox 坐标基于 1024px 大缩略图（thumb_large），便于前端裁切预览。
    """

    __tablename__ = "faces"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    person_id: Mapped[str | None] = mapped_column(ForeignKey("persons.id"), nullable=True, index=True)
    x: Mapped[int] = mapped_column(Integer)
    y: Mapped[int] = mapped_column(Integer)
    w: Mapped[int] = mapped_column(Integer)
    h: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # SFace 128 维 float32
    # 手动合并组：同一组的人在重聚类时强制归为同一人物（拆分时清除）
    group_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
