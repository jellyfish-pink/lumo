"""拾光集 Lumo 服务端入口（FastAPI 应用工厂）。"""
from __future__ import annotations

import logging
import threading

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .autoscan import start_autoscan_loop
from .config import settings
from .db import init_db
from .routers import ai as ai_router
from .routers import dav, imports, library, pairing, sync, system
from .trash import start_purge_loop
from .ai_index import start as start_ai_index
from .video_meta import start_duration_backfill
from .geo_backfill import start_backfill as start_geo_backfill

STATIC_DIR = settings.data_dir.parent / "static"


def create_app() -> FastAPI:
    init_db()
    app = FastAPI(title="Lumo", version=__version__,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")

    app.include_router(system.router)
    app.include_router(pairing.router)
    app.include_router(sync.router)
    app.include_router(library.router)
    app.include_router(imports.router)
    app.include_router(dav.router)
    app.include_router(ai_router.router)

    @app.on_event("startup")
    def _startup():
        from .db import get_session
        from .storage import load_from_db
        with get_session() as db:
            load_from_db(db)        # 备份存储位置（自定义根 + 历史根）
        start_purge_loop()      # 回收站过期清理线程（每小时检查一次）
        start_autoscan_loop()   # 导入文件夹定时扫描线程（间隔由设置页控制）
        start_ai_index()        # AI 索引线程（CLIP 向量 + 人脸聚类）
        start_duration_backfill()  # 视频时长回填线程（仅补缺失项，一次性）
        start_geo_backfill()      # 地点补算线程：补 GPS 解析与离线逆地理（一次性）
        # AI 模型缺失时后台自动下载（开源发行版；文件齐全时为空操作）
        try:
            from .model_dl import ensure_models
            ensure_models(background=True)
        except Exception:  # noqa: BLE001
            logging.getLogger("photovault").exception("模型下载检查异常")
        threading.Thread(target=_reconcile_once, daemon=True,
                         name="reconcile").start()   # 外部删除对账（一次性）

    def _reconcile_once():
        import time
        time.sleep(20)   # 等其余启动任务就绪，避免抢库
        try:
            from .trash import reconcile_originals
            reconcile_originals()
        except Exception:  # noqa: BLE001
            logging.getLogger("photovault").exception("启动对账异常")

    @app.get("/", include_in_schema=False)
    def index():
        if (STATIC_DIR / "index.html").exists():
            # no-cache：每次都向服务器验证版本，避免改版后浏览器一直用旧页面
            return FileResponse(STATIC_DIR / "index.html",
                                headers={"Cache-Control": "no-cache"})
        return {"app": "Lumo", "hint": "Web UI 未就绪，请访问 /api/docs 查看 API"}

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app


app = create_app()
