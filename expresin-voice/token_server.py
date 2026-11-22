"""ExpResin Voice PoC 的 LiveKit 会话桥。

职责刻意保持很窄：
1. 校验 ExpResin 登录令牌和实验会话归属；
2. 生成短时 LiveKit 房间令牌；
3. 通过 room dispatch metadata 把“本次会话的 Portal 令牌 + 会话 ID”
   交给同房间的 Agent，浏览器本身拿不到 Portal 令牌以外的额外秘密。

PoC 注意：Portal 令牌会进入 LiveKit dispatch metadata。生产版应改成
一次性、短 TTL、仅能访问单个实验会话的 voice context token。

启动：
    expresin-voice/.venv/Scripts/python.exe -m uvicorn token_server:app --app-dir expresin-voice --port 8010
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from livekit import api
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(HERE / ".env", override=False)

PORTAL_API_BASE = os.getenv("EXPRESIN_API_BASE", "http://127.0.0.1:8000").rstrip("/")
LIVEKIT_URL = os.getenv("LIVEKIT_URL", "").strip()
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY", "").strip()
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "").strip()
XAI_API_KEY = os.getenv("XAI_API_KEY", "").strip()
AGENT_NAME = os.getenv("LIVEKIT_AGENT_NAME", "expresin-voice").strip() or "expresin-voice"
VOICE_MODEL = os.getenv("XAI_VOICE_MODEL", "grok-voice-3.0").strip()
TOKEN_TTL_MINUTES = max(5, int(os.getenv("VOICE_TOKEN_TTL_MINUTES", "60")))
CORS_ORIGINS = [
    item.strip()
    for item in os.getenv(
        "VOICE_CORS_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173",
    ).split(",")
    if item.strip()
]

app = FastAPI(title="ExpResin Voice Bridge", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


class VoiceSessionIn(BaseModel):
    session_id: str


def _missing_config() -> list[str]:
    required = {
        "LIVEKIT_URL": LIVEKIT_URL,
        "LIVEKIT_API_KEY": LIVEKIT_API_KEY,
        "LIVEKIT_API_SECRET": LIVEKIT_API_SECRET,
        "XAI_API_KEY": XAI_API_KEY,
    }
    return [name for name, value in required.items() if not value]


def _bearer_token(value: str | None) -> str:
    if not value or not value.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少登录凭证")
    token = value[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="登录凭证为空")
    return token


def _safe_room_part(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_-]", "", value or "")[:28]
    return cleaned or secrets.token_hex(4)


@app.get("/api/voice/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "expresin-voice-bridge",
        "configured": not _missing_config(),
        "agent_name": AGENT_NAME,
        "model": VOICE_MODEL,
    }


@app.get("/api/voice/status")
def voice_status() -> dict:
    missing = _missing_config()
    return {
        "configured": not missing,
        "missing_env": missing,
        "agent_name": AGENT_NAME,
        "model": VOICE_MODEL,
        "portal_api_base": PORTAL_API_BASE,
        "livekit_url": LIVEKIT_URL,
        "ttl_minutes": TOKEN_TTL_MINUTES,
    }


@app.post("/api/voice/session")
async def create_voice_session(
    payload: VoiceSessionIn,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    missing = _missing_config()
    if missing:
        raise HTTPException(
            status_code=503,
            detail={"message": "语音服务尚未配置", "missing_env": missing},
        )

    portal_token = _bearer_token(authorization)
    session_id = str(payload.session_id or "").strip()
    if not session_id or len(session_id) > 128:
        raise HTTPException(status_code=422, detail="session_id 非法")

    headers = {"Authorization": f"Bearer {portal_token}"}
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            me_resp = await client.get(f"{PORTAL_API_BASE}/auth/me", headers=headers)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"无法连接 ExpResin 后端: {exc}") from exc
        if me_resp.status_code == 401:
            raise HTTPException(status_code=401, detail="登录已失效")
        if me_resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="登录状态校验失败")

        try:
            session_resp = await client.get(
                f"{PORTAL_API_BASE}/portal/assistant/sessions/{session_id}",
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"无法校验实验会话: {exc}") from exc
        if session_resp.status_code == 404:
            raise HTTPException(status_code=404, detail="实验会话不存在或不属于当前用户")
        if session_resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="实验会话校验失败")

    user = me_resp.json().get("user") or {}
    user_id = str(user.get("id") or "")
    display_name = str(user.get("display_name") or user.get("username") or "实验员")
    if not user_id:
        raise HTTPException(status_code=502, detail="登录用户信息不完整")

    room_name = f"expresin-voice-{_safe_room_part(user_id)}-{secrets.token_hex(4)}"
    participant_identity = f"voice_user_{_safe_room_part(user_id)}"
    dispatch_metadata = json.dumps(
        {
            "portal_token": portal_token,
            "portal_api_base": PORTAL_API_BASE,
            "session_id": session_id,
            "user_id": user_id,
            "participant_identity": participant_identity,
            "display_name": display_name,
        },
        ensure_ascii=False,
    )

    room_config = api.RoomConfiguration(
        agents=[
            api.RoomAgentDispatch(
                agent_name=AGENT_NAME,
                metadata=dispatch_metadata,
            )
        ]
    )
    token = (
        api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(participant_identity)
        .with_name(display_name)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
        .with_room_config(room_config)
        .with_ttl(timedelta(minutes=TOKEN_TTL_MINUTES))
        .to_jwt()
    )

    return {
        "server_url": LIVEKIT_URL,
        "participant_token": token,
        "room_name": room_name,
        "identity": participant_identity,
        "session_id": session_id,
        "agent_name": AGENT_NAME,
        "model": VOICE_MODEL,
        "expires_in": TOKEN_TTL_MINUTES * 60,
    }
