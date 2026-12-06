"""内容哈希工具。"""
from __future__ import annotations

import hashlib
from pathlib import Path

CHUNK = 1024 * 1024  # 1MB


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def short_hash(content_hash: str, length: int = 8) -> str:
    return content_hash[:length]
