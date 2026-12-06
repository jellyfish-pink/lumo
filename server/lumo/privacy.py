"""隐私空间：隐藏照片/人物的密码保护。

独立于管理登录密码的第二个密码。验证通过后签发短时解锁令牌
（内存态，默认 30 分钟过期），此后所有隐藏相关读写需携带
X-Unlock-Token 头。令牌随服务重启失效。
"""
from __future__ import annotations

import hashlib
import secrets
import time

from fastapi import Header, HTTPException
from sqlalchemy.orm import Session

from .autoscan import get_setting, set_setting

_KEY_HASH = "privacy_password_hash"
_KEY_SALT = "privacy_password_salt"

_UNLOCK_TTL_SEC = 30 * 60
_UNLOCK_TOKENS: dict[str, float] = {}   # token -> 过期时间戳


def _hash(salt: str, password: str) -> str:
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def is_enabled(db: Session) -> bool:
    """是否已设置隐私密码（未设置时解锁直接放行并在首次访问时引导设置）。"""
    return get_setting(db, _KEY_HASH) is not None


def set_password(db: Session, password: str) -> None:
    """设置/修改隐私密码（覆盖旧值，所有已发令牌保持有效至过期）。"""
    salt = secrets.token_hex(8)
    set_setting(db, _KEY_SALT, salt)
    set_setting(db, _KEY_HASH, _hash(salt, password))


def verify(db: Session, password: str) -> bool:
    stored = get_setting(db, _KEY_HASH)
    if stored is None:
        return False
    salt = get_setting(db, _KEY_SALT) or ""
    return secrets.compare_digest(stored, _hash(salt, password))


def issue_token() -> str:
    token = secrets.token_hex(16)
    _UNLOCK_TOKENS[token] = time.time() + _UNLOCK_TTL_SEC
    return token


def _check_token(token: str | None) -> bool:
    if not token:
        return False
    exp = _UNLOCK_TOKENS.get(token)
    if exp is None or exp < time.time():
        _UNLOCK_TOKENS.pop(token, None)
        return False
    return True


def require_unlock(db: Session, x_unlock_token: str | None) -> None:
    """隐藏空间读写鉴权：已设密码则必须持有效解锁令牌。

    未设置密码（未启用保护）时放行——兼容旧版行为，前端引导设置。
    """
    if not is_enabled(db):
        return
    if not _check_token(x_unlock_token):
        raise HTTPException(423, "隐私空间已锁定")
