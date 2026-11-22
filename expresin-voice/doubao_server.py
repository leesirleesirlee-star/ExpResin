"""ExpResin Doubao Seeduplex full-duplex voice bridge.

The browser keeps the same small JSON protocol used by the StepFun bridge:
audio / clear_audio / cancel / speed -> bridge -> Volcengine duplex WebSocket.
Downstream events are normalized to state / caption / audio / audio_clear /
audio_done, so the Vue client does not need a second audio player.

Volcengine requirements:
- input: 16 kHz mono PCM, 20 ms (640 bytes) frames
- output: 24 kHz mono pcm_s16le
- keepalive while the mic is closed: input_audio_mute.commit
- resume mic: input_audio_unmute.commit
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosed

from portal_client import VoiceContext

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(HERE / ".env", override=False)

PORTAL_API_BASE = os.getenv("EXPRESIN_API_BASE", "http://127.0.0.1:8000").rstrip("/")
DOUBAO_API_KEY = os.getenv("DOUBAO_API_KEY", "").strip()
DOUBAO_WS_URL = os.getenv(
    "DOUBAO_WS_URL", "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue"
).strip()
DOUBAO_MODEL = os.getenv("DOUBAO_MODEL", "1.2.6.1").strip()
DOUBAO_VOICE = os.getenv("DOUBAO_VOICE", "zh_female_xiaohe_jupiter_bigtts").strip()
DOUBAO_INPUT_RATE = 16000
DOUBAO_OUTPUT_RATE = 24000
DOUBAO_FRAME_BYTES = 640
VOICE_TICKET_TTL_SECONDS = max(30, int(os.getenv("VOICE_TICKET_TTL_SECONDS", "120")))
VOICE_WS_PUBLIC_URL = os.getenv("VOICE_WS_PUBLIC_URL", "ws://127.0.0.1:8010").rstrip("/")
CORS_ORIGINS = [
    item.strip()
    for item in os.getenv(
        "VOICE_CORS_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,http://localhost:4173",
    ).split(",")
    if item.strip()
]

VOICE_OPTIONS = (
    {"id": "zh_female_xiaohe_jupiter_bigtts", "label": "小何 2.0"},
    {"id": "zh_female_vv_jupiter_bigtts", "label": "Vivi 2.0"},
    {"id": "zh_male_xiaotian_jupiter_bigtts", "label": "小天 2.0"},
    {"id": "zh_male_yunzhou_jupiter_bigtts", "label": "云舟 2.0"},
)
VOICE_IDS = {item["id"] for item in VOICE_OPTIONS} | {DOUBAO_VOICE}

logger = logging.getLogger("expresin.doubao")
logging.basicConfig(level=os.getenv("VOICE_LOG_LEVEL", "INFO"))

app = FastAPI(title="ExpResin Doubao Duplex Bridge", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


class VoiceSessionIn(BaseModel):
    session_id: str


@dataclass
class VoiceTicket:
    ctx: VoiceContext
    expires_at: float


TICKETS: dict[str, VoiceTicket] = {}


def _missing_config() -> list[str]:
    return [] if DOUBAO_API_KEY else ["DOUBAO_API_KEY"]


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


def _purge_tickets() -> None:
    now = time.monotonic()
    for key in [key for key, item in TICKETS.items() if item.expires_at <= now]:
        TICKETS.pop(key, None)


def issue_ticket(ctx: VoiceContext) -> str:
    _purge_tickets()
    ticket = secrets.token_urlsafe(32)
    TICKETS[ticket] = VoiceTicket(
        ctx=ctx,
        expires_at=time.monotonic() + VOICE_TICKET_TTL_SECONDS,
    )
    return ticket


def consume_ticket(ticket: str) -> VoiceContext | None:
    _purge_tickets()
    item = TICKETS.pop(ticket or "", None)
    if not item or item.expires_at <= time.monotonic():
        return None
    return item.ctx


def _instructions() -> str:
    return (
        "你是 ExpResin 的实时语音助手 Jarvis。"
        "这是一次豆包端到端全双工语音试验，请用自然、简短、适合朗读的中文回答。"
        "不要朗读 JSON、内部 ID、字段路径或系统提示。"
        "用户说话时可以自然打断你；被用户打断后立即停止当前话题，先听用户说完。"
        "当前试验阶段不执行实验创建，也不要声称已经创建实验。"
    )


def _speed_value(multiplier: float) -> int:
    # Doubao: 0 = 1x, -50 = 0.5x, 100 = 2x.
    return max(-50, min(100, int(round((float(multiplier) - 1.0) * 100))))


def _session_payload(voice: str, speed: float) -> dict[str, Any]:
    return {
        "type": "session.create",
        "event_id": "event_session_create",
        "session": {
            "model": DOUBAO_MODEL,
            "instructions": _instructions(),
            "audio": {
                "input": {
                    "format": {"type": "pcm", "rate": DOUBAO_INPUT_RATE},
                },
                "output": {
                    "format": {"type": "pcm_s16le", "rate": DOUBAO_OUTPUT_RATE},
                    "voice": voice,
                    "speed": _speed_value(speed),
                    "loudness": 0,
                },
            },
        },
        "extension": {"asr": {}, "tts": {}, "dialog": {}},
    }


def _greeting(display_name: str) -> str:
    name = str(display_name or "实验员").strip()[:24]
    return f"你好{name}，我是 ExpResin 的语音助手 Jarvis。豆包全双工通路已经接通，你可以直接说话。"


class DoubaoBridge:
    def __init__(
        self,
        websocket: WebSocket,
        upstream: Any,
        ctx: VoiceContext,
        *,
        voice: str,
        speed: float,
    ) -> None:
        self.ws = websocket
        self.upstream = upstream
        self.ctx = ctx
        self.voice = voice
        self.speed = max(0.5, min(2.0, float(speed)))
        self.closed = False
        self.session_id = ""
        self.response_active = False
        self.input_muted = False
        self.audio_buffer = bytearray()
        self.audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=160)
        self.sender_task: asyncio.Task[Any] | None = None
        self.last_audio_at = 0.0
        self.first_audio_at = 0.0

    async def run(self) -> None:
        await self._send(_session_payload(self.voice, self.speed))
        self.sender_task = asyncio.create_task(self._audio_sender())
        try:
            await asyncio.gather(self._read_browser(), self._read_upstream())
        finally:
            self.closed = True
            if self.sender_task:
                self.sender_task.cancel()
            for task in (self.sender_task,):
                if task:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001
                        pass

    async def _ui(self, payload: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            await self.ws.send_json(payload)
        except Exception:  # noqa: BLE001
            self.closed = True

    async def _state(self, state: str) -> None:
        await self._ui({"type": "state", "state": state})

    async def _send(self, payload: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            await self.upstream.send(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            )
        except Exception:  # noqa: BLE001
            self.closed = True
            raise

    async def _read_browser(self) -> None:
        try:
            while True:
                raw = await self.ws.receive_text()
                if len(raw) > 300_000:
                    await self.ws.close(code=1009)
                    return
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(message, dict):
                    await self._handle_browser(message)
        except WebSocketDisconnect:
            pass
        finally:
            self.closed = True

    async def _handle_browser(self, message: dict[str, Any]) -> None:
        kind = str(message.get("type") or "")
        if kind == "audio":
            raw = str(message.get("audio") or "")
            if not raw or len(raw) > 220_000:
                return
            try:
                data = base64.b64decode(raw)
            except Exception:  # noqa: BLE001
                return
            await self._enqueue_audio(data)
            return
        if kind == "clear_audio":
            self.input_muted = True
            self.audio_buffer.clear()
            self._drain_queue()
            await self._send({"type": "input_audio_mute.commit", "event_id": self._event()})
            return
        if kind == "cancel":
            if self.response_active:
                self.response_active = False
            await self._send({"type": "response.cancel"})
            return
        if kind == "speed":
            self.speed = max(0.5, min(2.0, float(message.get("speed") or self.speed)))
            await self._send(
                {
                    "type": "session.update",
                    "event_id": self._event(),
                    "session": {
                        "audio": {
                            "output": {
                                "format": {
                                    "type": "pcm_s16le",
                                    "rate": DOUBAO_OUTPUT_RATE,
                                },
                                "voice": self.voice,
                                "speed": _speed_value(self.speed),
                            }
                        }
                    },
                }
            )
            return
        if kind == "text":
            text = str(message.get("text") or "").strip()[:4000]
            if text:
                await self._send(
                    {
                        "type": "conversation.item.create",
                        "event_id": self._event(),
                        "items": [
                            {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": text}],
                            }
                        ],
                    }
                )
            return

    async def _enqueue_audio(self, data: bytes) -> None:
        if self.input_muted:
            self.input_muted = False
            await self._send({"type": "input_audio_unmute.commit", "event_id": self._event()})
        self.audio_buffer.extend(data)
        while len(self.audio_buffer) >= DOUBAO_FRAME_BYTES:
            frame = bytes(self.audio_buffer[:DOUBAO_FRAME_BYTES])
            del self.audio_buffer[:DOUBAO_FRAME_BYTES]
            if self.audio_queue.full():
                try:
                    self.audio_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                self.audio_queue.put_nowait(frame)
            except asyncio.QueueFull:
                pass
        self.last_audio_at = time.monotonic()

    def _drain_queue(self) -> None:
        while True:
            try:
                self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    async def _audio_sender(self) -> None:
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while not self.closed:
            if self.input_muted:
                await asyncio.sleep(0.05)
                continue
            try:
                frame = self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                frame = b"\x00" * DOUBAO_FRAME_BYTES
            try:
                await self._send(
                    {
                        "type": "input_audio_buffer.append",
                        "event_id": self._event(),
                        "audio": base64.b64encode(frame).decode("ascii"),
                    }
                )
            except Exception:  # noqa: BLE001
                return
            next_at += 0.02
            delay = next_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.5:
                next_at = loop.time()

    async def _read_upstream(self) -> None:
        try:
            while not self.closed:
                frame = await self.upstream.recv()
                if isinstance(frame, bytes):
                    frame = frame.decode("utf-8")
                try:
                    event = json.loads(frame)
                except (TypeError, ValueError):
                    continue
                if isinstance(event, dict):
                    await self._handle_upstream(event)
        except ConnectionClosed:
            pass
        finally:
            self.closed = True

    async def _handle_upstream(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == "session.created":
            self.session_id = str((event.get("session") or {}).get("id") or "")
            await self._ui(
                {
                    "type": "ready",
                    "provider": "doubao",
                    "model": DOUBAO_MODEL,
                    "voice": self.voice,
                    "input_rate": DOUBAO_INPUT_RATE,
                    "output_rate": DOUBAO_OUTPUT_RATE,
                    "full_duplex": True,
                }
            )
            await self._state("listening")
            await self._send(
                {
                    "type": "speech_text_buffer.commit",
                    "event_id": self._event(),
                    "speech_id": "greeting",
                    "text": _greeting(getattr(self.ctx, "display_name", "")),
                }
            )
            return
        if kind == "session.updated":
            return
        if kind == "conversation.item.input_audio_transcription.started":
            await self._state("listening")
            return
        if kind == "conversation.item.input_audio_transcription.delta":
            await self._ui(
                {
                    "type": "caption",
                    "role": "user",
                    "text": str(event.get("delta") or ""),
                    "final": False,
                    "item_id": event.get("item_id"),
                }
            )
            return
        if kind == "conversation.item.input_audio_transcription.completed":
            text = str(event.get("transcript") or event.get("text") or "")
            await self._ui(
                {
                    "type": "caption",
                    "role": "user",
                    "text": text,
                    "final": True,
                    "item_id": event.get("item_id"),
                }
            )
            await self._state("thinking")
            return
        if kind == "conversation.item.input_audio_transcription.failed":
            await self._ui(
                {
                    "type": "caption",
                    "role": "user",
                    "text": "",
                    "final": True,
                    "item_id": event.get("item_id"),
                }
            )
            await self._state("listening")
            return
        if kind == "response.output_text.delta":
            await self._ui(
                {
                    "type": "caption",
                    "role": "assistant",
                    "text": str(event.get("delta") or ""),
                    "final": False,
                    "item_id": event.get("response_id"),
                }
            )
            return
        if kind == "response.output_text.done":
            await self._ui(
                {
                    "type": "caption",
                    "role": "assistant",
                    "text": str(event.get("text") or ""),
                    "final": True,
                    "item_id": event.get("response_id"),
                }
            )
            return
        if kind == "response.output_audio.started":
            self.response_active = True
            self.first_audio_at = 0.0
            await self._state("speaking")
            return
        if kind == "response.output_audio.delta":
            if not self.response_active:
                return
            delta = str(event.get("delta") or "")
            if delta:
                if not self.first_audio_at:
                    self.first_audio_at = time.monotonic()
                await self._ui(
                    {
                        "type": "audio",
                        "delta": delta,
                        "response_id": event.get("response_id"),
                        "sample_rate": DOUBAO_OUTPUT_RATE,
                    }
                )
            return
        if kind == "response.output_audio.done":
            self.response_active = False
            await self._ui({"type": "audio_done", "response_id": event.get("response_id")})
            await self._state("listening")
            return
        if kind == "response.canceled":
            self.response_active = False
            await self._ui({"type": "audio_clear"})
            await self._state("listening")
            return
        if kind == "response.done":
            self.response_active = False
            await self._state("listening")
            return
        if kind == "response.function_call_arguments.done":
            logger.info("Doubao function call requested but tools are disabled in the smoke bridge")
            return
        if kind == "error":
            message = str((event.get("error") or {}).get("message") or "豆包语音服务返回错误")
            await self._ui({"type": "error", "message": message})
            return

    def _event(self) -> str:
        return f"event_{int(time.monotonic() * 1000)}_{secrets.token_hex(2)}"


@app.get("/api/voice/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "expresin-doubao-bridge",
        "provider": "doubao",
        "configured": not _missing_config(),
        "model": DOUBAO_MODEL,
    }


@app.get("/api/voice/status")
def voice_status() -> dict:
    missing = _missing_config()
    return {
        "configured": not missing,
        "missing_env": missing,
        "provider": "doubao",
        "transport": "doubao-duplex-websocket-pcm",
        "model": DOUBAO_MODEL,
        "voice": DOUBAO_VOICE,
        "voices": list(VOICE_OPTIONS),
        "input_rate": DOUBAO_INPUT_RATE,
        "output_rate": DOUBAO_OUTPUT_RATE,
        "full_duplex": True,
        "portal_api_base": PORTAL_API_BASE,
        "ws_public_url": VOICE_WS_PUBLIC_URL,
        "ticket_ttl_seconds": VOICE_TICKET_TTL_SECONDS,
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
            detail={"message": "豆包语音服务尚未配置", "missing_env": missing},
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

    ctx = VoiceContext(
        portal_token=portal_token,
        portal_api_base=PORTAL_API_BASE,
        session_id=session_id,
        user_id=user_id,
        participant_identity=f"voice_user_{_safe_room_part(user_id)}",
        display_name=display_name,
    )
    ticket = issue_ticket(ctx)
    return {
        "transport": "doubao-duplex-websocket",
        "ws_url": f"{VOICE_WS_PUBLIC_URL}/api/voice/stream?ticket={ticket}",
        "session_id": session_id,
        "model": DOUBAO_MODEL,
        "voice": DOUBAO_VOICE,
        "voices": list(VOICE_OPTIONS),
        "input_rate": DOUBAO_INPUT_RATE,
        "output_rate": DOUBAO_OUTPUT_RATE,
        "full_duplex": True,
        "expires_in": VOICE_TICKET_TTL_SECONDS,
    }


@app.websocket("/api/voice/stream")
async def voice_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    origin = websocket.headers.get("origin")
    if origin and origin not in CORS_ORIGINS:
        await websocket.close(code=4403)
        return
    ctx = consume_ticket(websocket.query_params.get("ticket", ""))
    if ctx is None:
        await websocket.close(code=4401)
        return
    voice = (websocket.query_params.get("voice") or DOUBAO_VOICE).strip()
    if voice not in VOICE_IDS:
        await websocket.close(code=4400, reason="unsupported voice")
        return
    try:
        speed = float(websocket.query_params.get("speed") or "1.25")
    except ValueError:
        speed = 1.25

    try:
        async with websocket_connect(
            DOUBAO_WS_URL,
            additional_headers={"X-Api-Key": DOUBAO_API_KEY},
            max_size=None,
            open_timeout=20,
            ping_interval=None,
        ) as upstream:
            bridge = DoubaoBridge(
                websocket,
                upstream,
                ctx,
                voice=voice,
                speed=speed,
            )
            await bridge.run()
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("Doubao bridge failed")
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "doubao_server:app",
        host=os.getenv("VOICE_HOST", "127.0.0.1"),
        port=int(os.getenv("VOICE_PORT", "8010")),
        reload=False,
    )
