"""回收站生命周期测试：软删除 → 恢复 → 过期清理。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from photovault import ingest, models, trash
from photovault.config import settings
from tests.test_ingest import make_photo, make_session


def test_trash_restore_purge(tmp_path):
    session = make_session(tmp_path)
    src = tmp_path / "src" / "a.jpg"
    src.parent.mkdir()
    make_photo(src)

    r = ingest.ingest_file(session, src)
    asset = session.get(models.Asset, r.asset_id)
    stored = settings.originals_dir / asset.stored_path
    assert stored.exists()

    # 软删除 → 文件仍在
    asset.trashed = True
    asset.deleted_at = datetime.now(timezone.utc)
    session.commit()
    assert stored.exists()  # 回收站期间文件保留

    # 恢复
    asset.trashed = False
    asset.deleted_at = None
    session.commit()
    assert stored.exists()

    # 再次删除并过期 → purge 只清索引与缩略图，磁盘文件保留（当前设计）
    asset.trashed = True
    asset.deleted_at = datetime.now(timezone.utc) - timedelta(days=settings.trash_days + 1)
    session.commit()
    n = trash.purge_expired(session)
    assert n == 1
    assert stored.exists()          # 用户文件一律不动
    assert session.get(models.Asset, r.asset_id) is None
    # 缩略图已清理
    thumb = settings.thumbs_dir / Path(asset.thumb_rel).with_name(
        f"{Path(asset.thumb_rel).stem}_256.jpg")
    assert not thumb.exists()
