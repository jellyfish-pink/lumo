"""设备配对 API。"""
from __future__ import annotations

import socket

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..security import claim_pairing_code, create_pairing_code, pair_info_payload

router = APIRouter(prefix="/api/pair", tags=["pair"])


def _lan_ip() -> str:
    """探测本机局域网 IP（不真正发包）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


@router.post("/start")
def start_pairing(db: Session = Depends(get_db)) -> dict:
    """服务端生成一次性配对码（同时用于拼二维码）。"""
    code = create_pairing_code(db)
    payload = pair_info_payload(code, _lan_ip(), settings.port)
    return {"code": code, "qr_payload": payload,
            "qr_text": f"photovault://pair?host={payload['host']}&port={payload['port']}&code={code}"}


class ClaimBody(BaseModel):
    code: str
    device_name: str = "未命名设备"
    platform: str = "android"


@router.post("/claim")
def claim(body: ClaimBody, db: Session = Depends(get_db)) -> dict:
    token = claim_pairing_code(db, body.code, body.device_name, body.platform)
    if token is None:
        raise HTTPException(400, "配对码无效或已使用")
    return {"token": token}
