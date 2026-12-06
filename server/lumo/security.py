"""设备配对与令牌鉴权。"""
from __future__ import annotations

import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Device, PairingCode


def generate_pairing_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_pairing_code(session: Session) -> str:
    code = generate_pairing_code()
    session.add(PairingCode(code=code))
    session.commit()
    return code


def claim_pairing_code(session: Session, code: str, device_name: str, platform: str) -> str | None:
    """用配对码换取设备令牌。成功返回令牌明文（仅此一次可见），失败返回 None。"""
    pc = session.get(PairingCode, code)
    if pc is None or pc.used:
        return None
    pc.used = True
    token = secrets.token_hex(32)
    device = Device(name=device_name or "未命名设备", platform=platform or "android",
                    token_hash=hash_token(token))
    session.add(device)
    session.commit()
    return token


def authenticate_device(session: Session, token: str | None) -> Device | None:
    if not token:
        return None
    stmt = select(Device).where(Device.token_hash == hash_token(token), Device.revoked.is_(False))
    return session.execute(stmt).scalar_one_or_none()


def pair_info_payload(code: str, host_hint: str, port: int) -> dict:
    """配对二维码内容：App 扫码直连。"""
    return {"v": 1, "host": host_hint, "port": port, "code": code}
