"""ExpResin StepAudio Realtime 语音桥。

链路：
    浏览器 --WebSocket(PCM16/字幕/UI 事件)--> 本桥 --WebSocket--> StepFun Realtime
                                                ├─ 实验信息录入 -> 现有 FastAPI /messages
                                                ├─ 草稿查询     -> 现有 FastAPI form-state/missing-fields
                                                └─ 复杂分析     -> 新增 FastAPI /reason（DeepSeek）

安全边界：
- STEPFUN_API_KEY 只存在服务端，浏览器永远拿不到；
- 浏览器先用登录态 POST /api/voice/session 换取一次性、短时票据；
- WebSocket 通过票据鉴权，票据连接一次即失效；
- 模型不能直接创建实验，最终归档仍由前端二次确认。

启动：
    expresin-voice/.venv/Scripts/python.exe -m uvicorn stepfun_server:app \
      --app-dir expresin-voice --host 127.0.0.1 --port 8010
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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosed

from portal_client import PortalClient, PortalError, VoiceContext, state_for_model
import pages as page_registry

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(HERE / ".env", override=False)

PORTAL_API_BASE = os.getenv("EXPRESIN_API_BASE", "http://127.0.0.1:8000").rstrip("/")
STEPFUN_API_KEY = os.getenv("STEPFUN_API_KEY", "").strip()
STEPFUN_WS_URL = os.getenv(
    "STEPFUN_WS_URL", "wss://api.stepfun.com/v1/realtime"
).rstrip("/")
STEPFUN_MODEL = os.getenv(
    "STEPFUN_MODEL", "stepaudio-3-realtime-preview"
).strip()
STEPFUN_VOICE = os.getenv("STEPFUN_VOICE", "linjiajiejie").strip()
VOICE_OPTIONS = (
    {"id": "linjiajiejie", "label": "邻家姐姐"},
    {"id": "elegantgentle-female", "label": "气质温婉"},
    {"id": "livelybreezy-female", "label": "活力轻快"},
    {"id": "zhixingjiejie", "label": "知性姐姐"},
    {"id": "qingchunshaonv", "label": "清纯少女"},
    {"id": "wenrounansheng", "label": "温柔男声"},
    {"id": "cixingnansheng", "label": "磁性男声"},
)
VOICE_IDS = {item["id"] for item in VOICE_OPTIONS} | {STEPFUN_VOICE}
STEPFUN_VAD_PREFIX_MS = int(os.getenv("STEPFUN_VAD_PREFIX_MS", "300"))
STEPFUN_VAD_SILENCE_MS = int(os.getenv("STEPFUN_VAD_SILENCE_MS", "600"))
STEPFUN_VAD_THRESHOLD = int(os.getenv("STEPFUN_VAD_THRESHOLD", "2500"))
STEPFUN_MIN_SPEECH_MS = int(os.getenv("STEPFUN_MIN_SPEECH_MS", "220"))
# 播报中检测到人声后，持续这么久仍没停下才真正打断（> MIN_SPEECH，避免把回声当打断）。
# 不能等 speech_stopped：server_vad 的 silence_duration 有 600ms，那时候一句话已经播完了。
STEPFUN_BARGE_DEBOUNCE_MS = max(120, int(os.getenv("STEPFUN_BARGE_DEBOUNCE_MS", "260")))
STEPFUN_TOOL_TIMEOUT = max(20, int(os.getenv("STEPFUN_TOOL_TIMEOUT", "90")))
STEPFUN_ASYNC_GRACE_MS = max(300, int(os.getenv("STEPFUN_ASYNC_GRACE_MS", "900")))
VOICE_TICKET_TTL_SECONDS = max(30, int(os.getenv("VOICE_TICKET_TTL_SECONDS", "120")))
VOICE_WS_PUBLIC_URL = os.getenv(
    "VOICE_WS_PUBLIC_URL", "ws://127.0.0.1:8010"
).rstrip("/")
VOICE_FREE_UNTIL = os.getenv(
    "VOICE_FREE_UNTIL", "2026-11-23T12:00:00+08:00"
).strip()
CORS_ORIGINS = [
    item.strip()
    for item in os.getenv(
        "VOICE_CORS_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,http://localhost:4173",
    ).split(",")
    if item.strip()
]

logger = logging.getLogger("expresin.stepfun")
logging.basicConfig(level=os.getenv("VOICE_LOG_LEVEL", "INFO"))

app = FastAPI(title="ExpResin StepAudio Bridge", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


class VoiceSessionIn(BaseModel):
    session_id: str
    # 前端当前页面的轻量上下文（只取 id，标签与能力由服务端定义）。
    page: dict[str, Any] | None = None


@dataclass
class VoiceTicket:
    ctx: VoiceContext
    expires_at: float
    page: dict[str, Any]


@dataclass
class DelegatedJob:
    job_id: str
    call_id: str
    name: str
    args: dict[str, Any]
    created_at: float
    status: str = "running"
    result: str = ""
    error: str = ""
    task: asyncio.Task[Any] | None = None


TOOL_LABELS = {
    "get_experiment_status": "读取实验草稿",
    "record_experiment_details": "保存实验信息",
    "ask_deepseek": "DeepSeek 科研分析",
    "open_page": "切换页面",
    "set_theme": "切换主题",
    "end_conversation": "结束对话",
}


TICKETS: dict[str, VoiceTicket] = {}


# 工具按页面裁剪：没有表单的页面不声明写入工具，从根上避免「已填入右侧表单」这类错话。
TOOL_DEFINITIONS: dict[str, dict[str, Any]] = {
    "get_experiment_status": {
        "type": "function",
        "function": {
            "name": "get_experiment_status",
            "description": "读取当前实验草稿、已填字段和仍缺失的必填字段。开始引导或用户询问进度时调用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "record_experiment_details": {
        "type": "function",
        "function": {
            "name": "record_experiment_details",
            "description": (
                "把用户刚刚说出的实验信息保存到实验草稿。传入用户原话，不要自行拆分字段。"
                "用户提供名称、日期、实验类型、材料、温度、时间、比例等信息时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "details": {
                        "type": "string",
                        "description": "用户刚刚说出的原始中文描述，不要改写或总结。",
                    }
                },
                "required": ["details"],
            },
        },
    },
    "ask_deepseek": {
        "type": "function",
        "function": {
            "name": "ask_deepseek",
            "description": (
                "针对实验设计、配方比较、数据分析、异常原因等复杂问题调用 DeepSeek 推理。"
                "普通字段录入、简单确认和闲聊不要调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "需要 DeepSeek 分析的完整中文问题。",
                    },
                    "focus": {
                        "type": "string",
                        "description": "可选的分析侧重点，例如温度、配比或异常原因。",
                    },
                },
                "required": ["question"],
            },
        },
    },
    "open_page": {
        "type": "function",
        "function": page_registry.OPEN_PAGE_TOOL,
    },
    "set_theme": {
        "type": "function",
        "function": {
            "name": "set_theme",
            "description": (
                "切换界面的深色 / 浅色主题。用户说「切换深色模式」「切到浅色」「变暗一点」"
                "「换主题」时调用。target 用 dark 或 light；用户没指明方向时说「切换」就用 toggle。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["dark", "light", "toggle"],
                        "description": "目标主题：dark=深色，light=浅色，toggle=在深浅色之间切换。",
                    }
                },
                "required": ["target"],
            },
        },
    },
    "end_conversation": {
        "type": "function",
        "function": {
            "name": "end_conversation",
            "description": (
                "用户要结束/退出当前语音对话时说「结束对话」「退出」「再见」「先这样吧」等。"
                "调用后浏览器会向用户弹出二次确认，不要直接结束，等用户确认。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
}


def tools_for_page(page: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [TOOL_DEFINITIONS[name] for name in page_registry.tools_for(page)]


def _missing_config() -> list[str]:
    return [] if STEPFUN_API_KEY else ["STEPFUN_API_KEY"]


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
    expired = [key for key, item in TICKETS.items() if item.expires_at <= now]
    for key in expired:
        TICKETS.pop(key, None)


def issue_ticket(ctx: VoiceContext, page: dict[str, Any] | None = None) -> str:
    _purge_tickets()
    ticket = secrets.token_urlsafe(32)
    TICKETS[ticket] = VoiceTicket(
        ctx=ctx,
        expires_at=time.monotonic() + VOICE_TICKET_TTL_SECONDS,
        page=page_registry.normalize_page(page),
    )
    return ticket


def consume_ticket(ticket: str) -> VoiceTicket | None:
    _purge_tickets()
    item = TICKETS.pop(ticket or "", None)
    if not item or item.expires_at <= time.monotonic():
        return None
    return item


# 与 doubao 共用同一套页面快照收敛逻辑，避免两条链路字段口径不一致。
compact_form_state = page_registry.compact_form_state


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text[:limit]


def _parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _greeting(
    display_name: str,
    missing: list[dict[str, Any]],
    page: dict[str, Any] | None = None,
) -> str:
    page = page_registry.resolve_page(page)
    label = str(page.get("label") or "")
    hint = page_registry.greeting_hint(page)
    if page.get("form_scope") != "pre":
        tail = hint or "需要录实验信息的话，我可以带你去新建实验页。"
        return (
            f"你好{display_name}，我是 ExpResin 的语音实验助手 Jarvis，现在在{label}。{tail}"
        )
    ask = "，".join(
        str(item.get("label") or "")
        for item in missing[:2]
        if item.get("label")
    )
    if ask:
        return (
            f"你好{display_name}，我是 ExpResin 的实验语音助手。"
            f"你可以直接说实验安排，我会边聊边填进左侧表单。现在最需要补的是{ask}。"
        )
    return (
        f"你好{display_name}，我是 ExpResin 的实验语音助手。"
        "实验草稿的必填信息已经齐全，你可以直接说要修改什么，或在右侧检查面板确认归档。"
    )


def _instructions(page: dict[str, Any] | None = None) -> str:
    """页面化提示词 + StepFun 异步委托规则（快任务立即回、后台结果用 system 带回）。"""
    return (
        page_registry.build_instructions(page)
        + "\n【异步委托规则】\n"
        "1. 用户只是闲聊、询问你是谁或表达感谢时，直接回答，不调用工具。\n"
        "2. 只有用户提出配方设计、数据解释、原因分析等复杂科研问题时，才调用 ask_deepseek。"
        "它是异步委托：不要等结果，不要说“我还在等”，先简短确认已受理，"
        "然后继续和用户聊其他内容。\n"
        "3. 工具返回 accepted 只表示任务已受理，不是已完成。"
        "在后台结果回来前，不要声称已经保存、已经分析或已经创建。\n"
        "4. 后台任务完成后，系统会以 system 消息带回结果。"
        "届时用一到两句话自然转述，不要逐字朗读 JSON，也不要重复念完整长文。\n"
        "5. 用户纠正参数时，直接记录新值；如不确定是否覆盖，先复述一次再记录。\n"
        "6. 你可以被用户打断。用户开始说话时，立即停止当前输出，转为倾听。"
        "后台任务不会因为打断而取消，结果完成后会自然带回。"
    )


def _upstream_url() -> str:
    return f"{STEPFUN_WS_URL}?model={quote(STEPFUN_MODEL)}"


def _session_payload(
    voice: str | None = None, page: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "modalities": ["text", "audio"],
            "instructions": _instructions(page),
            "voice": voice or STEPFUN_VOICE,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "turn_detection": {
                "type": "server_vad",
                "prefix_padding_ms": STEPFUN_VAD_PREFIX_MS,
                "silence_duration_ms": STEPFUN_VAD_SILENCE_MS,
                "energy_awakeness_threshold": STEPFUN_VAD_THRESHOLD,
            },
            "tools": tools_for_page(page),
        },
    }


class StepFunBridge:
    """浏览器与 StepFun 之间的有状态语音桥。"""

    def __init__(
        self,
        ws: WebSocket,
        upstream: Any,
        ctx: VoiceContext,
        voice: str = STEPFUN_VOICE,
        page: dict[str, Any] | None = None,
    ):
        self.ws = ws
        self.upstream = upstream
        self.ctx = ctx
        self.voice = voice
        self.page = page_registry.resolve_page(page)
        self.page_session_id = ctx.session_id
        self.pending_page = ""
        self.last_end_at = 0.0
        self.portal = PortalClient(ctx, timeout=STEPFUN_TOOL_TIMEOUT)
        self.session_ready = False
        self.greeted = False
        self.response_active = False
        self.response_saw_audio = False
        self.response_saw_transcript = False
        self.response_saw_text = False
        self.response_done = False
        self.tool_outputs_sent = False
        self.assistant_partial = ""
        self.turn_started_at: float | None = None
        self.response_created_at: float | None = None
        self.first_audio_at: float | None = None
        self.pending_tool_calls: dict[str, str] = {}
        self.call_names: dict[str, str] = {}
        self.executed_calls: set[str] = set()
        self.tool_tasks: set[asyncio.Task[Any]] = set()
        self.followup_task: asyncio.Task[Any] | None = None
        self.async_ack_sent = False
        self.ack_pending = False
        self.user_speaking = False
        self.speech_started_at = 0.0
        self.speech_stopped_at = 0.0
        self.response_id = ""
        self.response_cancelled = False
        self.pending_barge_in = False
        self.barge_task: asyncio.Task[Any] | None = None
        self.config_dirty = False
        self.delivering_result = False
        self.jobs: dict[str, DelegatedJob] = {}
        self.pending_results: list[DelegatedJob] = []
        self.result_flush_task: asyncio.Task[Any] | None = None
        self.closed = False

    async def _ui(self, payload: dict[str, Any]) -> None:
        if self.closed:
            return
        await self.ws.send_text(json.dumps(payload, ensure_ascii=False))

    async def _send(self, payload: dict[str, Any]) -> None:
        await self.upstream.send(json.dumps(payload, ensure_ascii=False))

    async def _state(self, state: str, response_id: str = "") -> None:
        payload: dict[str, Any] = {"type": "state", "state": state}
        if response_id:
            payload["response_id"] = response_id
        await self._ui(payload)

    async def _apply_page(self, raw_page: Any, raw_session_id: Any = None) -> None:
        """前端上报当前页面：页面变化时同步新提示词与工具，必要时切换实验会话。"""
        page = page_registry.normalize_page(raw_page)
        target_page_id = page_registry.page_id(page)
        session_id = str(raw_session_id or "").strip()
        page_changed = target_page_id != page_registry.page_id(self.page)
        session_changed = False
        session_ok = True

        if session_id and session_id != self.ctx.session_id:
            session_ok = await self._switch_session(session_id)
            session_changed = session_ok

        self.page = page
        if target_page_id == self.pending_page:
            self.pending_page = ""

        if page_changed or session_changed:
            if self.response_active:
                # 正在播报时切页：提示词/工具等本轮结束再同步，避免打断 TTS。
                self.config_dirty = True
            else:
                await self._send(_session_payload(self.voice, self.page))
        await self._ui(
            {
                "type": "page_state",
                "page": target_page_id,
                "label": str(page.get("label") or ""),
                "path": str(page.get("path") or ""),
                "session_id": self.ctx.session_id,
                "synced": session_ok,
            }
        )

    async def _switch_session(self, session_id: str) -> bool:
        if session_id == self.ctx.session_id:
            self.page_session_id = session_id
            return True
        try:
            exists = await self.portal.session_exists(session_id)
        except PortalError:
            logger.warning("page session check failed sid=%s", session_id)
            return False
        if not exists:
            return False
        self.ctx = replace(self.ctx, session_id=session_id)
        self.portal = PortalClient(self.ctx, timeout=STEPFUN_TOOL_TIMEOUT)
        self.page_session_id = session_id
        return True

    def _cancel_message(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": "response.cancel"}
        if self.response_id:
            payload["response_id"] = self.response_id
        return payload

    async def _flush_session_config(self) -> None:
        if not self.config_dirty or self.response_active or self.closed:
            return
        self.config_dirty = False
        await self._send(_session_payload(self.voice, self.page))

    def _cancel_barge_task(self) -> None:
        task = self.barge_task
        self.barge_task = None
        if task and not task.done():
            task.cancel()

    def _schedule_barge_in(self) -> None:
        if self.barge_task and not self.barge_task.done():
            return
        self.barge_task = asyncio.create_task(self._confirm_barge_in())

    async def _confirm_barge_in(self) -> None:
        """播报中持续有人声：不等 server_vad 判停，主动停播并取消本轮回答。"""
        try:
            await asyncio.sleep(STEPFUN_BARGE_DEBOUNCE_MS / 1000)
        except asyncio.CancelledError:
            return
        if self.closed or not self.pending_barge_in or not self.user_speaking:
            return
        self.pending_barge_in = False
        await self._ui({"type": "audio_clear", "response_id": self.response_id})
        if self.response_active:
            self.response_active = False
            self.response_cancelled = True
            await self._send(self._cancel_message())
        await self._state("listening")

    async def run(self) -> None:
        tasks = [
            asyncio.create_task(self._read_upstream(), name="stepfun-upstream"),
            asyncio.create_task(self._read_browser(), name="stepfun-browser"),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, (WebSocketDisconnect, ConnectionClosed)):
                logger.warning("bridge task ended: %s", exc)
        await self._cancel_background_tasks()

    async def _cancel_background_tasks(self) -> None:
        tasks: list[asyncio.Task[Any]] = []
        for task in (self.followup_task, self.result_flush_task, self.barge_task):
            if task and not task.done():
                tasks.append(task)
        tasks.extend(task for task in self.tool_tasks if not task.done())
        tasks.extend(
            job.task
            for job in self.jobs.values()
            if job.task and not job.task.done()
        )
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _read_upstream(self) -> None:
        try:
            async for raw in self.upstream:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                try:
                    event = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(event, dict):
                    await self._handle_upstream(event)
        except ConnectionClosed:
            if not self.closed:
                logger.info("StepFun upstream closed")
        finally:
            self.closed = True
            try:
                await self.ws.close(code=1011)
            except Exception:  # noqa: BLE001 - 浏览器可能已经断开
                pass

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
            audio = str(message.get("audio") or "")
            if audio and len(audio) <= 200_000:
                await self._send({"type": "input_audio_buffer.append", "audio": audio})
            return
        if kind == "text":
            text = _clip(message.get("text"), 4000)
            if not text:
                return
            await self._send(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
            )
            self.turn_started_at = time.monotonic()
            await self._send({"type": "response.create"})
            return
        if kind == "clear_audio":
            await self._send({"type": "input_audio_buffer.clear"})
            return
        if kind == "page":
            await self._apply_page(message.get("page"), message.get("session_id"))
            return
        if kind == "cancel":
            if self.response_active:
                self.response_active = False
                self.response_cancelled = True
                # 客户端本地已经停播；这条事件保证其他调用方也能立刻清掉队列。
                await self._ui({"type": "audio_clear", "response_id": self.response_id})
                await self._send(self._cancel_message())
            return
        if kind == "ping":
            await self._ui({"type": "pong"})

    async def _handle_upstream(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == "session.created":
            await self._send(_session_payload(self.voice, self.page))
            return
        if kind == "session.updated":
            await self._on_ready()
            return
        if kind == "error":
            error = event.get("error") if isinstance(event.get("error"), dict) else event
            await self._ui(
                {
                    "type": "error",
                    "message": _clip(error.get("message"), 500) or "StepFun 返回错误",
                    "code": _clip(error.get("code"), 120),
                }
            )
            return
        if kind == "input_audio_buffer.speech_started":
            if self.user_speaking:
                return
            self.user_speaking = True
            self.speech_started_at = time.monotonic()
            if self.response_active and self.response_saw_audio:
                # 播报中的「语音开始」既可能是真人插话，也可能是扬声器回声。
                # 先起一个略长于 MIN_SPEECH 的定时器：持续说话才停播，
                # 用户马上停下（回声/咳嗽）则走 speech_stopped 的噪声分支。
                self.pending_barge_in = True
                self._schedule_barge_in()
                return
            await self._ui({"type": "audio_clear", "response_id": self.response_id})
            if self.response_active:
                self.response_active = False
                self.response_cancelled = True
                await self._send(self._cancel_message())
            await self._state("listening")
            return
        if kind == "input_audio_buffer.speech_stopped":
            self._cancel_barge_task()
            now = time.monotonic()
            speech_ms = (
                round((now - self.speech_started_at) * 1000)
                if self.speech_started_at
                else 0
            )
            self.user_speaking = False
            self.speech_started_at = 0.0
            if speech_ms < STEPFUN_MIN_SPEECH_MS:
                # 回声或瞬时噪声不应开启一轮“思考”，否则会出现助手说到一半被打断后卡住。
                self.pending_barge_in = False
                self.speech_stopped_at = 0.0
                await self._send({"type": "input_audio_buffer.clear"})
                if not self.response_active:
                    await self._state("listening")
                return
            if self.pending_barge_in:
                self.pending_barge_in = False
                await self._ui({"type": "audio_clear", "response_id": self.response_id})
                if self.response_active:
                    self.response_active = False
                    self.response_cancelled = True
                    await self._send(self._cancel_message())
            self.speech_stopped_at = now
            self.turn_started_at = now
            await self._state("thinking")
            self._schedule_result_flush()
            return
        if kind == "conversation.item.input_audio_transcription.completed":
            text = _clip(event.get("transcript"), 4000)
            if text:
                await self._ui(
                    {
                        "type": "caption",
                        "role": "user",
                        "text": text,
                        "final": True,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.created":
            response = event.get("response") if isinstance(event.get("response"), dict) else {}
            self.response_id = str(response.get("id") or "")
            if self.user_speaking:
                # server_vad 可能在用户仍在说话时抢先建 response；不要让它抢走当前轮次。
                self.response_active = False
                self.response_cancelled = True
                await self._send(self._cancel_message())
                return
            self.response_active = True
            self.response_cancelled = False
            self.pending_barge_in = False
            self.response_saw_audio = False
            self.response_saw_transcript = False
            self.response_saw_text = False
            if (
                self.followup_task
                and self.followup_task is not asyncio.current_task()
                and not self.followup_task.done()
            ):
                self.followup_task.cancel()
                self.followup_task = None
            self.response_done = False
            self.tool_outputs_sent = False
            self.async_ack_sent = False
            self.ack_pending = False
            self.delivering_result = False
            self.assistant_partial = ""
            self.response_created_at = time.monotonic()
            self.first_audio_at = None
            if self.turn_started_at is None:
                self.turn_started_at = self.response_created_at
            if not self.user_speaking:
                await self._state("thinking")
            return
        if kind == "response.audio.delta":
            if not self.response_active:
                return
            delta = str(event.get("delta") or "")
            if delta:
                if not self.response_saw_audio:
                    self.response_saw_audio = True
                    self.first_audio_at = time.monotonic()
                    anchor = self.turn_started_at or self.response_created_at or self.first_audio_at
                    first_audio_ms = round((self.first_audio_at - anchor) * 1000)
                    response_ms = (
                        round((self.first_audio_at - self.response_created_at) * 1000)
                        if self.response_created_at
                        else first_audio_ms
                    )
                    logger.info(
                        "first audio model=%s first_audio=%sms response=%sms",
                        STEPFUN_MODEL,
                        first_audio_ms,
                        response_ms,
                    )
                    await self._ui(
                        {
                            "type": "metrics",
                            "first_audio_ms": first_audio_ms,
                            "response_ms": response_ms,
                            "model": STEPFUN_MODEL,
                        }
                    )
                    await self._state("speaking", self.response_id)
                await self._ui(
                    {
                        "type": "audio",
                        "delta": delta,
                        "response_id": self.response_id,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.audio.done":
            if self.response_active:
                await self._ui(
                    {
                        "type": "audio_done",
                        "response_id": self.response_id,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.audio_transcript.delta":
            text = _clip(event.get("delta"), 4000)
            if text:
                self.response_saw_transcript = True
                self.assistant_partial += text
                await self._ui(
                    {
                        "type": "caption",
                        "role": "assistant",
                        "text": self.assistant_partial,
                        "final": False,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.audio_transcript.done":
            text = _clip(event.get("transcript"), 4000)
            if text:
                self.response_saw_transcript = True
                self.assistant_partial = text
                await self._ui(
                    {
                        "type": "caption",
                        "role": "assistant",
                        "text": text,
                        "final": True,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.text.delta":
            text = _clip(event.get("delta"), 4000)
            if text and not self.response_saw_transcript:
                self.response_saw_text = True
                self.assistant_partial += text
                await self._ui(
                    {
                        "type": "caption",
                        "role": "assistant",
                        "text": self.assistant_partial,
                        "final": False,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "response.text.done":
            text = _clip(event.get("text"), 4000)
            if text and not self.response_saw_transcript:
                self.assistant_partial = text
                await self._ui(
                    {
                        "type": "caption",
                        "role": "assistant",
                        "text": text,
                        "final": True,
                        "item_id": event.get("item_id"),
                    }
                )
            return
        if kind == "conversation.item.created":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or "")
                name = str(item.get("name") or "")
                if call_id and name:
                    self.call_names[call_id] = name
            return
        if kind == "response.function_call_arguments.done":
            await self._start_tool_call(event)
            return
        if kind == "response.done":
            response = event.get("response") if isinstance(event.get("response"), dict) else {}
            done_id = str(response.get("id") or "")
            if self.response_id and done_id and done_id != self.response_id:
                return
            if not self.response_cancelled:
                for item in response.get("output") or []:
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        await self._start_tool_call(
                            {
                                "call_id": item.get("call_id") or item.get("id"),
                                "name": item.get("name"),
                                "arguments": item.get("arguments"),
                            }
                        )
            self.response_id = ""
            await self._on_response_done(str(response.get("status") or ""))
            return

    async def _on_ready(self) -> None:
        if self.session_ready:
            return
        self.session_ready = True
        await self._ui(
            {
                "type": "ready",
                "session_id": self.ctx.session_id,
                "model": STEPFUN_MODEL,
                "voice": self.voice,
                "free_until": VOICE_FREE_UNTIL,
            }
        )
        await self._state("idle")
        if not self.greeted:
            self.greeted = True
            await self._greet()

    async def _greet(self) -> None:
        missing: list[dict[str, Any]] = []
        if self.page.get("can_read_status"):
            try:
                missing = (await self.portal.get_state()).get("missing") or []
            except PortalError:
                missing = []
        greeting = _greeting(self.ctx.display_name or "实验员", missing, self.page)
        self.turn_started_at = time.monotonic()
        await self._send(
            {
                "type": "response.create",
                "session": {
                    "instructions": (
                        "请你原样无修改地输出下面的话，只输出这句问候语："
                        + greeting
                    )
                },
            }
        )

    async def _on_response_done(self, status: str) -> None:
        self.response_active = False
        self.response_done = True
        self.ack_pending = False
        await self._flush_session_config()
        if status.lower() in {"cancelled", "canceled", "failed"}:
            self.response_cancelled = False
            self.tool_outputs_sent = False
            self.async_ack_sent = False
            await self._state("listening")
            self._schedule_result_flush()
            return
        self.response_cancelled = False
        if self.tool_outputs_sent:
            # 模型已经说过“我先查一下”，就不要再补一轮“已受理”。
            if self.async_ack_sent and (self.response_saw_audio or self.user_speaking):
                self.tool_outputs_sent = False
                self.async_ack_sent = False
                await self._state("listening")
                self._schedule_result_flush()
                return
            await self._state("thinking")
            self._schedule_followup()
            return
        await self._state("listening")
        self._schedule_result_flush()

    def _schedule_followup(self) -> None:
        if self.closed:
            return
        if not self.followup_task or self.followup_task.done():
            self.followup_task = asyncio.create_task(self._followup_response())

    async def _followup_response(self) -> None:
        # 官方建议等前一段语音播放完再触发 response.create。
        await asyncio.sleep(0.35)
        while self.user_speaking and not self.closed:
            await asyncio.sleep(0.2)
        if self.closed or self.response_active:
            return
        self.turn_started_at = time.monotonic()
        await self._send(
            {
                "type": "response.create",
                "response": {"modalities": ["text", "audio"]},
            }
        )

    async def _start_tool_call(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("call_id") or event.get("id") or "")
        if not call_id or call_id in self.executed_calls:
            return
        name = str(event.get("name") or self.call_names.get(call_id) or "")
        if not name:
            return
        args = _parse_tool_arguments(event.get("arguments"))
        job_id = f"job_{secrets.token_hex(4)}"
        job = DelegatedJob(
            job_id=job_id,
            call_id=call_id,
            name=name,
            args=args,
            created_at=time.monotonic(),
        )
        self.jobs[job_id] = job
        self.executed_calls.add(call_id)
        self.pending_tool_calls[call_id] = name
        await self._ui(
            {
                "type": "delegation",
                "job_id": job_id,
                "call_id": call_id,
                "tool": name,
                "label": TOOL_LABELS.get(name, name),
                "status": "running",
                "mode": "delegated",
            }
        )
        job.task = asyncio.create_task(
            self._run_delegated_job(job),
            name=f"job-{name}",
        )
        dispatch = asyncio.create_task(
            self._dispatch_job(job),
            name=f"dispatch-{name}",
        )
        self.tool_tasks.add(dispatch)
        dispatch.add_done_callback(self.tool_tasks.discard)

    async def _dispatch_job(self, job: DelegatedJob) -> None:
        """快任务直接回答；超过 grace 的任务先回执，再后台完成。"""
        try:
            task = job.task
            if task is None:
                return
            done, _ = await asyncio.wait(
                {task},
                timeout=STEPFUN_ASYNC_GRACE_MS / 1000,
            )
            if task in done:
                await self._send_tool_output(job, job.result, fast=True)
                return

            self.async_ack_sent = True
            self.ack_pending = True
            await self._ui(
                {
                    "type": "delegation",
                    "job_id": job.job_id,
                    "call_id": job.call_id,
                    "tool": job.name,
                    "label": TOOL_LABELS.get(job.name, job.name),
                    "status": "running",
                    "mode": "async",
                }
            )
            await self._send_tool_output(
                job,
                json.dumps(
                    {
                        "status": "accepted",
                        "job_id": job.job_id,
                        "message": (
                            "任务已受理，正在后台执行。不要声称已经完成；"
                            "先继续和用户对话，结果完成后会自动带回。"
                        ),
                    },
                    ensure_ascii=False,
                ),
                fast=False,
            )
            await task
            if job.status in {"completed", "failed"}:
                await self._queue_result(job)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 委托任务不能拖垮语音桥
            logger.warning("dispatch job %s failed", job.job_id, exc_info=True)
        finally:
            self.pending_tool_calls.pop(job.call_id, None)

    async def _run_delegated_job(self, job: DelegatedJob) -> None:
        try:
            if job.name == "get_experiment_status":
                result = await self._tool_get_status()
            elif job.name == "record_experiment_details":
                result = await self._tool_record_details(_clip(job.args.get("details"), 4000))
            elif job.name == "ask_deepseek":
                result = await self._tool_ask_deepseek(
                    _clip(job.args.get("question"), 2000),
                    _clip(job.args.get("focus"), 500),
                )
            elif job.name == "open_page":
                result = await self._tool_open_page(
                    _clip(job.args.get("page"), 32),
                    _clip(job.args.get("reason"), 200),
                )
            elif job.name == "set_theme":
                result = await self._tool_set_theme(_clip(job.args.get("target"), 12))
            elif job.name == "end_conversation":
                result = await self._tool_end_conversation()
            else:
                result = "未知工具，请重新询问用户。"
            job.result = result
            job.status = "completed"
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except Exception:  # noqa: BLE001 - 工具失败不能打断语音会话
            logger.warning("tool %s failed", job.name, exc_info=True)
            job.status = "failed"
            job.result = "后台任务执行失败。请告诉用户稍后再试，不要声称已经保存或分析完成。"
        finally:
            if not self.closed:
                elapsed_ms = round((time.monotonic() - job.created_at) * 1000)
                await self._ui(
                    {
                        "type": "delegation",
                        "job_id": job.job_id,
                        "call_id": job.call_id,
                        "tool": job.name,
                        "label": TOOL_LABELS.get(job.name, job.name),
                        "status": job.status,
                        "mode": "delegated",
                        "elapsed_ms": elapsed_ms,
                        "summary": _clip(job.result, 160),
                    }
                )

    async def _send_tool_output(self, job: DelegatedJob, output: str, *, fast: bool) -> None:
        if self.closed:
            return
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": job.call_id,
                    "output": _clip(output, 6000),
                },
            }
        )
        self.tool_outputs_sent = True
        if fast:
            await self._ui(
                {
                    "type": "delegation",
                    "job_id": job.job_id,
                    "call_id": job.call_id,
                    "tool": job.name,
                    "label": TOOL_LABELS.get(job.name, job.name),
                    "status": "delivered",
                    "mode": "fast",
                }
            )
        if self.response_done:
            self._schedule_followup()

    async def _queue_result(self, job: DelegatedJob) -> None:
        if self.closed or job.delivered:
            return
        if job not in self.pending_results:
            self.pending_results.append(job)
        self._schedule_result_flush()

    def _schedule_result_flush(self) -> None:
        if self.closed or not self.pending_results:
            return
        if not self.result_flush_task or self.result_flush_task.done():
            self.result_flush_task = asyncio.create_task(
                self._flush_results_when_idle(),
                name="delegated-results",
            )

    async def _flush_results_when_idle(self) -> None:
        while not self.closed and self.pending_results:
            if self.user_speaking:
                await asyncio.sleep(0.35)
                continue
            if self.response_active or self.tool_outputs_sent or self.delivering_result:
                await asyncio.sleep(0.35)
                continue
            # 给刚结束的用户话轮一个启动窗口，避免把后台结果插到用户问题前面。
            if self.speech_stopped_at and time.monotonic() - self.speech_stopped_at < 0.8:
                await asyncio.sleep(0.2)
                continue
            await self._deliver_results()
            return

    async def _deliver_results(self) -> None:
        jobs = self.pending_results[:]
        if not jobs:
            return
        self.pending_results.clear()
        chunks: list[str] = []
        for job in jobs:
            elapsed = round((time.monotonic() - job.created_at) * 1000)
            job.delivered = True
            chunks.append(
                f"- {TOOL_LABELS.get(job.name, job.name)}（{elapsed / 1000:.1f}s）："
                f"{_clip(job.result, 2600)}"
            )
            await self._ui(
                {
                    "type": "delegation",
                    "job_id": job.job_id,
                    "call_id": job.call_id,
                    "tool": job.name,
                    "label": TOOL_LABELS.get(job.name, job.name),
                    "status": "delivered",
                    "mode": "async",
                    "elapsed_ms": elapsed,
                }
            )
        prompt = (
            "以下是刚才后台任务的完成结果，不是用户的新发言。"
            "请在合适的时候用一到两句话自然告诉用户；不要逐字朗读 JSON，"
            "不要声称没有执行，也不要重复念完整长文。\n"
            + "\n".join(chunks)
        )
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "system",
                    "content": [{"type": "input_text", "text": _clip(prompt, 8000)}],
                },
            }
        )
        self.delivering_result = True
        self.turn_started_at = time.monotonic()
        await self._send(
            {
                "type": "response.create",
                "response": {"modalities": ["text", "audio"]},
            }
        )

    async def _tool_get_status(self) -> str:
        try:
            state = await self.portal.get_state()
        except PortalError:
            return "读取实验草稿失败，请让用户稍后重试。"
        await self._send_form_state(state)
        return state_for_model(state)

    async def _tool_record_details(self, details: str) -> str:
        if not details:
            return "没有可记录的内容，请让用户再说一次。"
        if not self.page.get("can_record"):
            label = str(self.page.get("label") or "当前页面")
            return (
                f"当前是{label}，这页没有可填写的实验表单，不要声称已经保存。"
                "请先调用 open_page 打开新建实验页，再让用户说一遍。"
            )
        try:
            payload = await self.portal.record_details(details)
        except PortalError:
            return "保存实验信息失败。请让用户再说一次，不要声称已经保存。"
        form_state = payload.get("form_state") or {}
        if isinstance(form_state, dict):
            fields = form_state.get("fields") or []
        else:
            fields = form_state if isinstance(form_state, list) else []
        state = {
            "fields": fields,
            "missing": payload.get("missing") or [],
            "deferred": [],
        }
        await self._send_form_state(state)
        reply = _clip(payload.get("reply"), 800)
        extracted = payload.get("extracted") or []
        labels = [
            str(item.get("label") or item.get("field_path") or "")
            for item in extracted
            if isinstance(item, dict) and (item.get("label") or item.get("field_path"))
        ]
        saved = (
            "已保存字段：" + "、".join(labels[:6])
            if labels
            else "本轮后端没有确认新的字段"
        )
        return f"{saved}。{reply}\n{state_for_model(state)}"

    async def _tool_ask_deepseek(self, question: str, focus: str) -> str:
        if not question:
            return "没有需要分析的问题，请让用户补充具体问题。"
        try:
            payload = await self.portal.reason(question, focus=focus or None)
        except PortalError:
            return "科研推理服务暂时不可用。请告诉用户稍后再问，或先把实验信息填完。"
        answer = _clip(payload.get("answer"), 4000)
        if not answer:
            return "DeepSeek 没有返回可用结论，请让用户补充实验数据。"
        await self._ui(
            {
                "type": "reasoning",
                "question": question,
                "answer": answer,
                "model": payload.get("model"),
                "elapsed": payload.get("elapsed"),
            }
        )
        return answer

    async def _send_form_state(self, state: dict[str, Any]) -> None:
        compact = compact_form_state(state)
        await self._ui({"type": "form_state", **compact})

    async def _tool_open_page(self, target: str, reason: str) -> str:
        page = page_registry.normalize_page(target)
        target_id = page_registry.page_id(page)
        if target_id not in page_registry.NAVIGABLE_PAGES:
            return "目标页面不存在。可用页面：新建实验、数据识别、实验档案、工作台、语音实验台。"
        self.page = page
        self.pending_page = target_id
        await self._ui(
            {
                "type": "navigate",
                "page": target_id,
                "label": str(page.get("label") or ""),
                "path": str(page.get("path") or ""),
                "reason": reason,
            }
        )
        # 页面能力变了，立刻把新的提示词与工具集合推给上游会话。
        # 但正在播报时先挂起：中途 session.update 会让 TTS 出现可听见的停顿。
        if self.response_active:
            self.config_dirty = True
        else:
            await self._send(_session_payload(self.voice, self.page))
        return page_registry.open_page_result(target_id)

    async def _tool_set_theme(self, target: str) -> str:
        target = target if target in ("dark", "light", "toggle") else "toggle"
        await self._ui({"type": "set_theme", "target": target})
        label = {"dark": "深色", "light": "浅色", "toggle": "主题"}[target]
        return f"已请求切换为{label}，浏览器会立即生效。"

    async def _tool_end_conversation(self) -> str:
        now = time.monotonic()
        if now - self.last_end_at < 5.0:
            return "已请求用户确认结束对话，请等待用户确认。"
        self.last_end_at = now
        await self._ui({"type": "end_conversation"})
        return "已请求用户确认结束对话，请等待用户确认，不要重复请求。"


@app.get("/api/voice/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "expresin-stepfun-bridge",
        "provider": "stepfun",
        "configured": not _missing_config(),
        "model": STEPFUN_MODEL,
    }


@app.get("/api/voice/status")
def voice_status() -> dict:
    missing = _missing_config()
    return {
        "configured": not missing,
        "missing_env": missing,
        "provider": "stepfun",
        "transport": "websocket-pcm16",
        "model": STEPFUN_MODEL,
        "voice": STEPFUN_VOICE,
        "voices": list(VOICE_OPTIONS),
        "free_until": VOICE_FREE_UNTIL,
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

    ctx = VoiceContext(
        portal_token=portal_token,
        portal_api_base=PORTAL_API_BASE,
        session_id=session_id,
        user_id=user_id,
        participant_identity=f"voice_user_{_safe_room_part(user_id)}",
        display_name=display_name,
    )
    ticket = issue_ticket(ctx, payload.page)
    return {
        "transport": "stepfun-realtime",
        "ws_url": f"{VOICE_WS_PUBLIC_URL}/api/voice/stream?ticket={ticket}",
        "session_id": session_id,
        "model": STEPFUN_MODEL,
        "voice": STEPFUN_VOICE,
        "voices": list(VOICE_OPTIONS),
        "page": page_registry.normalize_page(payload.page),
        "expires_in": VOICE_TICKET_TTL_SECONDS,
    }


@app.websocket("/api/voice/stream")
async def voice_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    origin = websocket.headers.get("origin")
    if origin and origin not in CORS_ORIGINS:
        await websocket.close(code=4403)
        return
    ticket = consume_ticket(websocket.query_params.get("ticket", ""))
    if ticket is None:
        await websocket.close(code=4401)
        return
    ctx = ticket.ctx
    voice = (websocket.query_params.get("voice") or STEPFUN_VOICE).strip()
    if voice not in VOICE_IDS:
        await websocket.close(code=4400, reason="unsupported voice")
        return

    try:
        async with websocket_connect(
            _upstream_url(),
            additional_headers={"Authorization": f"Bearer {STEPFUN_API_KEY}"},
            max_size=None,
            open_timeout=20,
            ping_interval=20,
            ping_timeout=20,
        ) as upstream:
            bridge = StepFunBridge(websocket, upstream, ctx, voice=voice, page=ticket.page)
            await bridge.run()
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - 上游失败要关闭浏览器会话
        logger.exception("StepFun bridge failed")
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "stepfun_server:app",
        host=os.getenv("VOICE_HOST", "127.0.0.1"),
        port=int(os.getenv("VOICE_PORT", "8010")),
        reload=False,
    )
