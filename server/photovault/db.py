"""数据库连接与会话管理。"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .models import Base

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    connect_args={"check_same_thread": False, "timeout": 30},  # 忙等 30s，避免偶发锁冲突直接报错
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragma(dbapi_conn, _rec):
    """每个连接启用 WAL + 忙等：读不阻塞写、写不阻塞读，写写冲突时等待而非报错。

    WAL 下写锁只在提交瞬间持有，配合各处"短事务"改造，扫描/索引/网页请求
    可安全并发（人物索引与导入同时跑不再互相锁死）。
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    settings.ensure_dirs()
    _migrate_db_filename()
    Base.metadata.create_all(engine)
    _migrate()


def _migrate_db_filename() -> None:
    """v1.12.1 起 数据库统一叫 lumo.db；老库 photovault.db 自动改名迁移。"""
    import os
    new = settings.db_path
    old = new.with_name("photovault.db")
    if old.exists() and not new.exists():
        try:
            os.replace(old, new)
            for ext in ("-wal", "-shm"):
                po = old.with_name(old.name + ext)
                if po.exists():
                    os.replace(po, new.with_name(new.name + ext))
        except OSError as e:
            print(f"数据库改名失败（不影响使用）: {e}")


def _migrate() -> None:
    """轻量列迁移：开发期 schema 演进时给已有表补列（SQLite）。"""
    from sqlalchemy import text

    needed = {
        "assets": [
            ("favorite", "BOOLEAN DEFAULT 0"),
            ("hidden", "BOOLEAN DEFAULT 0"),
            ("thumb_rel", "VARCHAR(256)"),
            ("media_type", "VARCHAR(16) DEFAULT 'photo'"),
            ("deleted_at", "DATETIME"),
            ("embedding", "BLOB"),
            ("focal_length", "FLOAT"),
            ("f_number", "FLOAT"),
            ("exposure", "VARCHAR(16)"),
            ("iso", "INTEGER"),
            ("place_manual", "BOOLEAN DEFAULT 0"),
        ],
        "faces": [
            ("group_id", "VARCHAR(32)"),
        ],
        "persons": [
            ("hidden", "BOOLEAN DEFAULT 0"),
        ],
    }
    with engine.connect() as conn:
        for table, cols in needed.items():
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if not existing:
                continue
            for name, ddl in cols:
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        conn.commit()


@contextmanager
def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI 依赖。"""
    with get_session() as session:
        yield session
