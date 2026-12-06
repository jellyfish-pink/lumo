"""入库管线冒烟测试：去重、同名智能判重、原地索引。"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from photovault import ingest, models
from photovault.config import settings


def make_session(tmp_path: Path):
    settings.data_dir = tmp_path / "data"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.db_path}")
    models.Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def make_photo(path: Path, color=(200, 30, 30), size=(640, 480)) -> None:
    Image.new("RGB", size, color).save(path, "JPEG")


def test_dedup_same_content(tmp_path):
    session = make_session(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    a = src_dir / "IMG_1.jpg"
    make_photo(a)

    r1 = ingest.ingest_file(session, a)
    assert r1.status == "stored"
    r2 = ingest.ingest_file(session, a)
    assert r2.status == "duplicate"  # 内容相同 → 跳过
    assets = session.execute(select(models.Asset)).scalars().all()
    assert len(assets) == 1


def test_same_name_same_file_skipped(tmp_path):
    """落盘目录已有同名且同内容文件 → 复用现有物理文件，不产生副本。"""
    session = make_session(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    a = src_dir / "photo.jpg"
    make_photo(a)

    r = ingest.ingest_file(session, a)
    assert r.status == "stored"

    # 第二次：换个路径同样内容的文件（模拟另一设备备份同一张）
    b = tmp_path / "another" / "photo.jpg"
    b.parent.mkdir()
    shutil.copy2(a, b)
    r2 = ingest.ingest_file(session, b)
    assert r2.status == "duplicate"


def test_same_name_different_file_gets_hash_suffix(tmp_path):
    """同名但内容不同 → 加短哈希后缀，两个文件都入库。"""
    session = make_session(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    a = src_dir / "IMG_1.jpg"
    make_photo(a, color=(255, 0, 0))
    b = src_dir / "IMG_1.jpg"

    r1 = ingest.ingest_file(session, a)
    assert r1.status == "stored"
    stored_path = session.get(models.Asset, r1.asset_id).stored_path

    # 覆盖同名文件为不同内容再入库（模拟改名/重拍）
    make_photo(b, color=(0, 255, 0))
    r2 = ingest.ingest_file(session, b)
    assert r2.status == "stored"
    stored2 = session.get(models.Asset, r2.asset_id).stored_path
    assert stored2 != stored_path
    assert "_" in Path(stored2).stem  # 带哈希后缀


def test_in_place_import(tmp_path):
    """原地索引：文件留在原位置，只建索引。"""
    session = make_session(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    a = outside / "trip.jpg"
    make_photo(a)

    r = ingest.ingest_file(session, a, source="import", in_place=True)
    assert r.status == "stored"
    asset = session.get(models.Asset, r.asset_id)
    assert Path(asset.stored_path).is_absolute()
    assert a.exists()  # 文件没被移动
    # 缩略图已生成
    thumb = (settings.thumbs_dir / Path(asset.thumb_rel).with_name(
        f"{Path(asset.thumb_rel).stem}_256.jpg"))
    assert thumb.exists()
