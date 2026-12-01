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
import audioop
import base64
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
DOUBAO_TOOL_TIMEOUT = max(20, int(os.getenv("DOUBAO_TOOL_TIMEOUT", "90")))
# 两种豆包协议不能混用状态机：
# - Seeduplex 1.2.6.1：官方 demo 在 ASR 首字事件清空播放队列，服务端自行让路；
# - Seed-Realtime 1.3.0.0：response.created/canceled/done 驱动播放，ASR 只做字幕。
DOUBAO_NATIVE_RESPONSE_EVENTS = DOUBAO_MODEL == "1.3.0.0"
# 1.2 在当前账号实测会等旧 TTS 结束后才上报 ASR started。仅依赖该事件仍会
# 把上一句播完，因此在桥内对 post-AEC 的上行 PCM 做可持续观测的快速打断。
DOUBAO_PCM_BARGE_IN = os.getenv("DOUBAO_PCM_BARGE_IN", "1").strip().lower() not in {
    "0",
    "false",
}
DOUBAO_PCM_BARGE_RMS = max(120, int(os.getenv("DOUBAO_PCM_BARGE_RMS", "520")))
DOUBAO_PCM_BARGE_FRAMES = max(2, int(os.getenv("DOUBAO_PCM_BARGE_FRAMES", "4")))
# 豆包只能在"听到声音"时触发回答，键盘输入必须自己走一轮带工具的对话，
# 否则打字就没有页面意识（会说"我不是页面操作工具"）。
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
DEEPSEEK_TEXT_MODEL = (
    os.getenv("DEEPSEEK_MODEL_FLASH") or os.getenv("DEEPSEEK_MODEL_PRO") or "deepseek-chat"
).strip()
VOICE_WS_PUBLIC_URL = os.getenv("VOICE_WS_PUBLIC_URL", "ws://127.0.0.1:8010").rstrip("/")
# 上游域名会轮询解析到十几个地址，其中少数会丢 SYN。asyncio 会按顺序逐个
# 连接并共用同一个 open_timeout，排在坏地址上就会整体超时（表现为"点了没反应"）。
# 这里先并发探测挑一个可用地址，只覆盖 TCP 目标，Host 头与 TLS SNI 仍是原域名。
DOUBAO_CONNECT_PROBE = max(0.3, float(os.getenv("DOUBAO_CONNECT_PROBE", "1.5")))
DOUBAO_CONNECT_CACHE_SECONDS = max(0.0, float(os.getenv("DOUBAO_CONNECT_CACHE", "120")))
_upstream_host_cache: dict[str, tuple[str, float]] = {}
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

async def _warm_upstream_host_cache() -> None:
    """后台预热/刷新上游地址缓存，避免缓存过期后重连阻塞在探测上。"""
    interval = max(15.0, DOUBAO_CONNECT_CACHE_SECONDS / 2)
    while True:
        try:
            await _pick_upstream_host(DOUBAO_WS_URL, force=True)
        except Exception:  # noqa: BLE001 - 预热失败不影响服务，下轮再试
            logger.exception("doubao upstream warm failed")
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    task = asyncio.create_task(_warm_upstream_host_cache())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="ExpResin Doubao Duplex Bridge", version="0.1.0", lifespan=_lifespan)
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


TOOL_LABELS = {
    "get_experiment_status": "读取实验草稿",
    "record_experiment_details": "保存实验信息",
    "ask_deepseek": "DeepSeek 科研分析",
    "open_page": "切换页面",
    "set_theme": "切换主题",
    "end_conversation": "结束对话",
}


# 豆包全双工 Function Calling 使用扁平结构：type/name/description/parameters 同级。
# 工具按页面裁剪：没有表单的页面不声明写入工具，从根上避免「已填入右侧表单」这类错话。
TOOL_DEFINITIONS: dict[str, dict[str, Any]] = {
    "get_experiment_status": {
        "type": "function",
        "name": "get_experiment_status",
        "description": "读取当前实验草稿、已填字段和仍缺失的必填字段。开始引导或用户询问进度时调用。",
        "parameters": {"type": "object", "properties": {}},
    },
    "record_experiment_details": {
        "type": "function",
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
    "ask_deepseek": {
        "type": "function",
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
    "open_page": page_registry.OPEN_PAGE_TOOL,
    "set_theme": {
        "type": "function",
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
    "end_conversation": {
        "type": "function",
        "name": "end_conversation",
        "description": (
            "用户要结束/退出当前语音对话时说「结束对话」「退出」「再见」「先这样吧」等。"
            "调用后浏览器会向用户弹出二次确认，不要直接结束，等用户确认。"
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


def tools_for_page(page: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [TOOL_DEFINITIONS[name] for name in page_registry.tools_for(page)]


def _openai_tool_specs(page: dict[str, Any] | None) -> list[dict[str, Any]]:
    """豆包的扁平工具声明转成 OpenAI/DeepSeek 的 function 结构。"""
    specs: list[dict[str, Any]] = []
    for tool in tools_for_page(page):
        spec = {key: value for key, value in tool.items() if key != "type"}
        specs.append({"type": "function", "function": spec})
    return specs


def _instructions(page: dict[str, Any] | None = None) -> str:
    """页面化系统提示词：页面职责 + 该页硬性措辞 + 通用规则。"""
    return (
        page_registry.build_instructions(page)
        + "\n【全双工说明】这是一次豆包端到端全双工语音对话，可以自然打断；"
        "被用户打断后立即停止当前话题，先听用户说完。"
        "涉及实验设计、配方、工艺参数、性能表现、异常原因等专业问题时，必须先调用 ask_deepseek，"
        "不要用通用知识直接给结论；工具返回后再用口语简要说明。"
        "当前试验阶段不执行实验创建，也不要声称已经创建实验。"
    )


def _speed_value(multiplier: float) -> int:
    # Doubao: 0 = 1x, -50 = 0.5x, 100 = 2x.
    return max(-50, min(100, int(round((float(multiplier) - 1.0) * 100))))


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _session_payload(
    voice: str, speed: float, page: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "type": "session.create",
        "event_id": "event_session_create",
        "session": {
            "model": DOUBAO_MODEL,
            "instructions": _instructions(page),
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
            "tools": tools_for_page(page),
        },
        "extension": {"asr": {}, "tts": {}, "dialog": {}},
    }


def _greeting(display_name: str, page: dict[str, Any] | None = None) -> str:
    name = str(display_name or "实验员").strip()[:24]
    label = str((page or {}).get("label") or "当前页面")
    hint = page_registry.greeting_hint(page)
    tail = hint or "你可以直接说话。"
    return f"你好{name}，我是 ExpResin 的语音助手 Jarvis，现在在{label}。{tail}"


class DoubaoBridge:
    def __init__(
        self,
        websocket: WebSocket,
        upstream: Any,
        ctx: VoiceContext,
        *,
        voice: str,
        speed: float,
        page: dict[str, Any] | None = None,
    ) -> None:
        self.ws = websocket
        self.upstream = upstream
        self.ctx = ctx
        self.voice = voice
        self.speed = max(0.5, min(2.0, float(speed)))
        self.closed = False
        self.session_id = ""
        self.page = page_registry.resolve_page(page)
        self.page_session_id = ctx.session_id
        self.pending_page = ""
        self.response_active = False
        self.response_id = ""
        # 已经被打断/取消的 response：晚到的音频包直接丢弃，避免客户端把上一句播完。
        self.canceled_responses: dict[str, float] = {}
        # 页面切换时先把提示词/工具挂起，等本轮回答结束再推给上游（中途 session.update
        # 会让正在播报的语音出现一次可听见的停顿）。
        self.config_dirty = False
        self.last_nav_target = ""
        self.last_nav_at = 0.0
        # 结束对话请求的去抖：模型偶尔会重复调用 end_conversation，避免确认框反复弹出。
        self.last_end_at = 0.0
        self.native_response_events = DOUBAO_NATIVE_RESPONSE_EVENTS
        self.user_speech_started_at = 0.0
        self.mic_noise_rms = 80.0
        self.barge_speech_frames = 0
        self.mic_frames = 0
        self.input_muted = False
        self.audio_buffer = bytearray()
        self.audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=160)
        self.sender_task: asyncio.Task[Any] | None = None
        self.last_audio_at = 0.0
        self.first_audio_at = 0.0
        self.audio_chars = 0
        self.portal = PortalClient(ctx, timeout=DOUBAO_TOOL_TIMEOUT)
        self.executed_calls: set[str] = set()
        self.tool_tasks: set[asyncio.Task[Any]] = set()
        self.text_task: asyncio.Task[Any] | None = None

    async def run(self) -> None:
        await self._send(_session_payload(self.voice, self.speed, self.page))
        self.sender_task = asyncio.create_task(self._audio_sender())

        # 两个 reader 谁先结束都意味着会话终止。这里必须用 FIRST_COMPLETED 而不是
        # gather：gather 要等两个 reader 都退出，而上游断开后 _read_browser 仍阻塞在
        # receive_text 上，run() 永远不返回，浏览器侧 WebSocket 会一直僵死。
        browser_task = asyncio.create_task(self._read_browser(), name="doubao-browser")
        upstream_task = asyncio.create_task(self._read_upstream(), name="doubao-upstream")
        done, pending = await asyncio.wait(
            (browser_task, upstream_task), return_when=asyncio.FIRST_COMPLETED
        )
        # 上游先断开、浏览器还连着时，必须主动关闭浏览器侧，让前端立刻进入重连，
        # 而不是僵死到下一次发送失败才收到 1011。
        upstream_closed_first = upstream_task in done and browser_task in pending

        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        # 记录非预期异常（不打断后续清理）。
        for task in done:
            if task.cancelled():
                continue
            exc = task.exception()
            if exc and not isinstance(
                exc, (WebSocketDisconnect, ConnectionClosed, asyncio.CancelledError)
            ):
                logger.warning("doubao bridge reader ended: %s", exc)

        self.closed = True

        if upstream_closed_first:
            try:
                await self.ws.close(code=1012, reason="upstream closed")
            except Exception:  # noqa: BLE001
                pass

        if self.sender_task:
            self.sender_task.cancel()
        for task in self.tool_tasks:
            task.cancel()
        for task in (self.sender_task, *self.tool_tasks):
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

    async def _state(self, state: str, response_id: str = "") -> None:
        payload: dict[str, Any] = {"type": "state", "state": state}
        if response_id:
            payload["response_id"] = response_id
        await self._ui(payload)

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

    def _mark_canceled(self, response_id: str) -> None:
        key = str(response_id or "").strip()
        if not key:
            return
        now = time.monotonic()
        self.canceled_responses[key] = now + 30
        if len(self.canceled_responses) <= 24:
            return
        for rid, until in list(self.canceled_responses.items()):
            if until <= now:
                self.canceled_responses.pop(rid, None)

    def _is_canceled(self, response_id: str) -> bool:
        key = str(response_id or "").strip()
        if not key:
            return False
        until = self.canceled_responses.get(key)
        if not until:
            return False
        if until <= time.monotonic():
            self.canceled_responses.pop(key, None)
            return False
        return True

    async def _flush_session_config(self) -> None:
        """回答播报结束后再同步页面提示词/工具，避免中途打断 TTS。"""
        if not self.config_dirty or self.response_active or self.closed:
            return
        self.config_dirty = False
        await self._push_session_config()

    async def _cancel_playback(self, response_id: str, *, notify_upstream: bool) -> None:
        """本地打断：先让浏览器静音并清空播放队列，再决定是否通知上游停止生成。"""
        rid = str(response_id or self.response_id or "").strip()
        self.response_active = False
        self.response_id = ""
        self.barge_speech_frames = 0
        self._mark_canceled(rid)
        await self._ui({"type": "audio_clear", "response_id": rid})
        if notify_upstream:
            await self._send({"type": "response.cancel", "event_id": self._event()})
        await self._state("listening")
        await self._flush_session_config()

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

    async def _apply_page(
        self, raw_page: Any, raw_session_id: Any = None
    ) -> None:
        """接收前端页面上报：页面可能变了，页面绑定的实验会话也可能变了。

        前端是页面会话的唯一来源（新建实验页初始化、或从语音台带草稿跳转），
        但服务端必须先校验会话归属，不能拿浏览器给的任意 session_id 直接写数据。
        """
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
                # 正在说话时切页：只挂起配置，等 response.done 后再推送。
                self.config_dirty = True
            else:
                await self._push_session_config()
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
        """把草稿读写目标切到页面当前的实验会话；失败时保留旧会话。"""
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
        self.portal = PortalClient(self.ctx, timeout=DOUBAO_TOOL_TIMEOUT)
        self.page_session_id = session_id
        return True

    async def _push_session_config(self) -> None:
        """页面变化后同步新的提示词与工具集合（豆包 session.update 为全量覆盖）。"""
        session: dict[str, Any] = {
            "instructions": _instructions(self.page),
            "tools": tools_for_page(self.page),
        }
        # 官方 demo 的 session.update 会带上当前 session.id；1.2 虽然有时也接受
        # 无 id 更新，但显式携带能避免更新落到错误/空会话。
        if self.session_id:
            session["id"] = self.session_id
        logger.info(
            "doubao config push page=%s tools=%s",
            page_registry.page_id(self.page),
            len(session["tools"]),
        )
        await self._send(
            {
                "type": "session.update",
                "event_id": self._event(),
                "session": session,
            }
        )

    def _pcm_barge_detected(self, pcm: bytes) -> bool:
        """1.2 快速兜底：直接检查浏览器 post-AEC 的上行 PCM。

        1.3 有原生 response.canceled，不走这里。1.2 只有连续 4 个有效人声帧才
        打断；阈值同时参考连接期间缓慢估计的环境噪声，静音和短脉冲不会触发。
        """
        if self.native_response_events or not DOUBAO_PCM_BARGE_IN:
            return False
        if len(pcm) < 2 or len(pcm) % 2:
            return False
        rms = audioop.rms(pcm, 2)
        self.mic_frames += 1
        if not self.response_active:
            self.barge_speech_frames = 0
            if 0 < rms < 900:
                self.mic_noise_rms = self.mic_noise_rms * 0.98 + rms * 0.02
            return False
        threshold = max(DOUBAO_PCM_BARGE_RMS, self.mic_noise_rms * 4)
        if rms >= threshold:
            self.barge_speech_frames += 1
        else:
            self.barge_speech_frames = 0
        if self.mic_frames % 50 == 0:
            logger.info(
                "doubao mic level rms=%s threshold=%s speech_frames=%s",
                rms,
                round(threshold),
                self.barge_speech_frames,
            )
        if self.barge_speech_frames < DOUBAO_PCM_BARGE_FRAMES:
            return False
        logger.info(
            "doubao pcm barge-in response=%s rms=%s threshold=%s frames=%s",
            self.response_id,
            rms,
            round(threshold),
            self.barge_speech_frames,
        )
        self.barge_speech_frames = 0
        return True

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
            if data and not self.input_muted and self._pcm_barge_detected(data):
                # 先停旧回答，再继续把这段用户人声送往上游；不等 ASR started。
                await self._cancel_playback(self.response_id, notify_upstream=True)
            await self._enqueue_audio(data)
            return
        if kind == "clear_audio":
            self.input_muted = True
            self.audio_buffer.clear()
            self._drain_queue()
            await self._send({"type": "input_audio_mute.commit", "event_id": self._event()})
            return
        if kind == "cancel":
            # 1.2 支持客户端 response.cancel；1.3 已废弃上行 cancel，手动停播只需
            # 在桥和播放器两侧作废旧 response，原生用户打断仍由服务端驱动。
            response_id = str(message.get("response_id") or self.response_id or "").strip()
            if self.response_active:
                await self._cancel_playback(
                    response_id,
                    notify_upstream=not self.native_response_events,
                )
            elif not self.native_response_events:
                await self._send({"type": "response.cancel", "event_id": self._event()})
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
                await self._start_text_turn(text)
            return
        if kind == "page":
            await self._apply_page(message.get("page"), message.get("session_id"))
            return

    async def _start_text_turn(self, text: str) -> None:
        """键盘提问走项目 LLM：豆包没有文本触发回答的入口，只负责朗读。"""
        await self._state("thinking")
        if self.text_task and not self.text_task.done():
            self.text_task.cancel()
        self.text_task = asyncio.create_task(self._answer_text_turn(text))
        self.tool_tasks.add(self.text_task)
        self.text_task.add_done_callback(self.tool_tasks.discard)

    async def _answer_text_turn(self, text: str) -> None:
        payload: dict[str, Any] = {}
        try:
            if DEEPSEEK_API_KEY:
                answer = await self._text_tool_loop(text)
                payload = {"model": DEEPSEEK_TEXT_MODEL}
            else:
                payload = await self.portal.reason(text)
                answer = _clip(payload.get("answer"), 4000)
            if not answer:
                answer = "这个问题我暂时没有拿到可用的结论，可以换个问法再说一次。"
        except PortalError:
            answer = "查询知识库超时了，可以再说一次，或者把实验信息补全后再问。"
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("doubao text turn failed", exc_info=True)
            answer = "刚才处理这个问题时出错了，可以再说一次。"

        await self._ui(
            {"type": "caption", "role": "assistant", "text": answer, "final": True}
        )
        await self._ui(
            {
                "type": "reasoning",
                "question": text,
                "answer": answer,
                "model": payload.get("model"),
                "elapsed": payload.get("elapsed"),
            }
        )
        # 上下文必须 user/assistant 成对提交，服务端才会真正接收。
        await self._send(
            {
                "type": "conversation.item.create",
                "event_id": self._event(),
                "items": [
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": text}],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "input_text", "text": answer}],
                    },
                ],
            }
        )
        await self._speak_text(answer)

    async def _chat_once(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": DEEPSEEK_TEXT_MODEL,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 700,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        async with httpx.AsyncClient(timeout=45.0) as http:
            response = await http.post(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        return data if isinstance(data, dict) else {}

    async def _text_tool_loop(self, text: str) -> str:
        """键盘输入同样带着页面画像和工具走，行为和说话保持一致。"""
        system = (
            _instructions(self.page)
            + "\n【键盘输入】用户正在打字，不是说话：回答控制在三句以内，不要用列表。"
            "需要跳页或写表单时必须调用工具；不要说自己是纯文本模型或无法操作页面。"
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ]
        answer = ""
        for _ in range(4):
            data = await self._chat_once(messages, _openai_tool_specs(self.page))
            choice = (data.get("choices") or [{}])[0] or {}
            message = choice.get("message") or {}
            calls = message.get("tool_calls") or []
            if not calls:
                answer = str(message.get("content") or "").strip()
                break
            messages.append(
                {
                    "role": "assistant",
                    "content": str(message.get("content") or ""),
                    "tool_calls": calls,
                }
            )
            for index, call in enumerate(calls):
                function = call.get("function") or {}
                name = str(function.get("name") or "").strip()
                raw_args = function.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except (TypeError, ValueError):
                    args = {}
                call_id = str(call.get("id") or f"text_call_{index}")
                _, _, output = await self._execute_tool(
                    call_id, name, args if isinstance(args, dict) else {}
                )
                messages.append({"role": "tool", "tool_call_id": call_id, "content": output})
        if not answer:
            data = await self._chat_once(messages, [])
            choice = (data.get("choices") or [{}])[0] or {}
            answer = str((choice.get("message") or {}).get("content") or "").strip()
        return answer

    async def _speak_text(self, text: str) -> None:
        if not text:
            return
        if self.response_active:
            await self._cancel_playback(
                self.response_id,
                notify_upstream=not self.native_response_events,
            )
        logger.info("doubao tts request chars=%s", len(text))
        await self._send(
            {
                "type": "speech_text_buffer.commit",
                "event_id": self._event(),
                "speech_id": self._event(),
                "text": _clip(text, 900),
            }
        )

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
            # 豆包全双工的工具声明走 session.update（全量覆盖），session.create 里可能被忽略。
            await self._push_session_config()
            await self._send(
                {
                    "type": "speech_text_buffer.commit",
                    "event_id": self._event(),
                    "speech_id": "greeting",
                    "text": _greeting(
                        getattr(self.ctx, "display_name", ""), self.page
                    ),
                }
            )
            return
        if kind == "session.updated":
            session = event.get("session") if isinstance(event.get("session"), dict) else {}
            # 1.2 的 ack 只回 session.id，不回显 tools；不能把 0 当成配置失败。
            logger.info(
                "doubao session.updated id=%s tools_echo=%s",
                str(session.get("id") or "-"),
                len(session.get("tools") or []),
            )
            return
        if kind == "response.created":
            # Seed-Realtime 1.3：新一轮回复的唯一开播信号。event 示例只有 question_id，
            # 因此桥内统一沿用这个 turn id，不要求后续 TTS 事件一定带同一个 response_id。
            self.response_active = True
            self.response_id = str(
                event.get("response_id") or event.get("question_id") or self._event()
            )
            self.first_audio_at = 0.0
            self.audio_chars = 0
            self.barge_speech_frames = 0
            logger.info("doubao response created turn=%s", self.response_id)
            await self._state("speaking", self.response_id)
            return
        if kind == "conversation.item.input_audio_transcription.started":
            now = time.monotonic()
            self.user_speech_started_at = now
            played_ms = (now - self.first_audio_at) * 1000 if self.first_audio_at else 0.0
            logger.info(
                "doubao user speech started active=%s played=%sms native_events=%s",
                self.response_active,
                round(played_ms),
                self.native_response_events,
            )
            if self.native_response_events:
                # 1.3 的 ASR 与播放器状态完全解耦，只能等 response.canceled。
                return
            if self.response_active:
                # 1.2 官方 demo 的原生打断方式：首字事件立即清空本地队列，服务端会
                # 自己让路。不要加预热/冷却，也不要画蛇添足地回发 response.cancel。
                await self._cancel_playback(self.response_id, notify_upstream=False)
                return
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
            # 语音模型偶尔会只口头答应、不真正发 open_page 工具调用（首轮更常见）。
            # 对「带我去/打开/跳到某页」这类明确命令做确定性兜底；普通问句不跳。
            target = page_registry.detect_navigation_intent(text)
            if target:
                logger.info("doubao navigation intent target=%s", target)
                await self._tool_open_page(target, "语音指令直接跳转")
            if not self.native_response_events:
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
            upstream_response_id = str(event.get("response_id") or "")
            if self.native_response_events and self.response_active:
                # response.created 已经推进了 UI；TTS started 只代表首段音频就绪。
                logger.info("doubao audio started turn=%s", self.response_id)
                return
            response_id = upstream_response_id or self.response_id
            if self._is_canceled(response_id) or self._is_canceled(upstream_response_id):
                # 已被打断的 response 又发 started：保持静音，等上游回 canceled/done。
                return
            self.response_active = True
            self.response_id = response_id
            self.first_audio_at = 0.0
            self.audio_chars = 0
            self.barge_speech_frames = 0
            logger.info("doubao audio started response=%s", response_id)
            await self._state("speaking", response_id)
            return
        if kind == "response.output_audio.delta":
            response_id = (
                self.response_id
                if self.native_response_events
                else str(event.get("response_id") or self.response_id or "")
            )
            if not self.response_active or self._is_canceled(response_id):
                return
            if (
                not self.native_response_events
                and self.response_id
                and response_id
                and response_id != self.response_id
            ):
                return
            delta = str(event.get("delta") or "")
            if delta:
                if not self.first_audio_at:
                    self.first_audio_at = time.monotonic()
                self.audio_chars += len(delta)
                await self._ui(
                    {
                        "type": "audio",
                        "delta": delta,
                        "response_id": response_id,
                        "sample_rate": DOUBAO_OUTPUT_RATE,
                    }
                )
            return
        if kind == "response.output_audio.done":
            response_id = (
                self.response_id or str(event.get("response_id") or "")
                if self.native_response_events
                else str(event.get("response_id") or self.response_id or "")
            )
            if self._is_canceled(response_id):
                return
            if not self.native_response_events and not self.response_active:
                return
            if (
                not self.native_response_events
                and self.response_id
                and response_id
                and response_id != self.response_id
            ):
                return
            self.response_active = False
            logger.info("doubao audio done chars=%s", self.audio_chars)
            await self._ui({"type": "audio_done", "response_id": response_id})
            if not self.native_response_events:
                self.response_id = ""
                await self._state("listening")
            # 1.3 的 response.done 才负责把 UI 切回 listening；音频本地播完由播放器判断。
            return
        if kind == "response.canceled":
            response = event.get("response") if isinstance(event.get("response"), dict) else {}
            response_id = str(
                event.get("response_id")
                or response.get("id")
                or self.response_id
                or event.get("question_id")
                or ""
            )
            logger.info("doubao response canceled turn=%s", response_id)
            self.response_active = False
            self.response_id = ""
            self._mark_canceled(response_id)
            await self._ui({"type": "audio_clear", "response_id": response_id})
            await self._state("listening")
            await self._flush_session_config()
            return
        if kind == "response.done":
            response = event.get("response") if isinstance(event.get("response"), dict) else {}
            done_id = str(response.get("id") or event.get("response_id") or "")
            if (
                not self.native_response_events
                and self.response_id
                and done_id
                and done_id != self.response_id
            ):
                return
            self.response_active = False
            if not self.native_response_events:
                self.response_id = ""
            await self._state("listening")
            await self._flush_session_config()
            return
        if kind == "response.function_call_arguments.done":
            await self._start_tool_call(event)
            return
        if kind == "error":
            message = str((event.get("error") or {}).get("message") or "豆包语音服务返回错误")
            await self._ui({"type": "error", "message": message})
            return

    async def _start_tool_call(self, event: dict[str, Any]) -> None:
        # 官方下行结构：调用项在 items 数组里，每项自带 call_id/name/arguments。
        raw_items = event.get("items")
        calls = raw_items if isinstance(raw_items, list) and raw_items else [event]
        pending: list[tuple[str, str, dict[str, Any]]] = []
        for item in calls:
            if not isinstance(item, dict):
                continue
            call_id = str(item.get("call_id") or item.get("id") or "")
            name = str(item.get("name") or "")
            if not call_id or not name or call_id in self.executed_calls:
                continue
            self.executed_calls.add(call_id)
            pending.append((call_id, name, _parse_tool_arguments(item.get("arguments"))))
        if not pending:
            return
        logger.info(
            "doubao tool calls=%s",
            ",".join(name for _, name, _ in pending),
        )
        for call_id, name, _ in pending:
            await self._ui(
                {
                    "type": "delegation",
                    "call_id": call_id,
                    "tool": name,
                    "label": TOOL_LABELS.get(name, name),
                    "status": "running",
                }
            )
        task = asyncio.create_task(
            self._run_tools(pending),
            name="doubao-tools",
        )
        self.tool_tasks.add(task)
        task.add_done_callback(self.tool_tasks.discard)

    async def _run_tools(self, calls: list[tuple[str, str, dict[str, Any]]]) -> None:
        # 并行调用需聚合后一次性回传，服务端才会继续生成回复。
        results = await asyncio.gather(
            *(self._execute_tool(call_id, name, args) for call_id, name, args in calls)
        )
        await self._send_tool_outputs(results)

    async def _execute_tool(
        self, call_id: str, name: str, args: dict[str, Any]
    ) -> tuple[str, str, str]:
        try:
            if name == "get_experiment_status":
                output = await self._tool_get_status()
            elif name == "record_experiment_details":
                output = await self._tool_record_details(_clip(args.get("details"), 4000))
            elif name == "ask_deepseek":
                output = await self._tool_ask_deepseek(
                    _clip(args.get("question"), 2000),
                    _clip(args.get("focus"), 500),
                )
            elif name == "open_page":
                output = await self._tool_open_page(
                    _clip(args.get("page"), 32),
                    _clip(args.get("reason"), 200),
                )
            elif name == "set_theme":
                output = await self._tool_set_theme(_clip(args.get("target"), 12))
            elif name == "end_conversation":
                output = await self._tool_end_conversation()
            else:
                output = "未知工具，请重新询问用户。"
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 工具失败不能打断语音会话
            logger.warning("doubao tool %s failed", name, exc_info=True)
            output = "后台任务执行失败。请告诉用户稍后再试，不要声称已经保存或分析完成。"
        return call_id, name, output

    async def _send_tool_outputs(self, results: list[tuple[str, str, str]]) -> None:
        if self.closed or not results:
            return
        await self._send(
            {
                "type": "conversation.item.create",
                "event_id": self._event(),
                "items": [
                    {
                        "type": "message",
                        "role": "tool",
                        "call_id": call_id,
                        "content": [{"type": "input_text", "text": _clip(output, 6000)}],
                    }
                    for call_id, _, output in results
                ],
            }
        )
        for call_id, name, output in results:
            await self._ui(
                {
                    "type": "delegation",
                    "call_id": call_id,
                    "tool": name,
                    "label": TOOL_LABELS.get(name, name),
                    "status": "delivered",
                    "summary": _clip(output, 160),
                }
            )

    async def _tool_get_status(self) -> str:
        try:
            state = await self.portal.get_state()
        except PortalError:
            return "读取实验草稿失败，请让用户稍后重试。"
        # 同时把快照推给页面，让左侧表单与状态面板和语音保持同步。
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
        # form_state 是 {session_id, fields} 对象，fields 才是字段数组。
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

    async def _tool_open_page(self, target: str, reason: str) -> str:
        page = page_registry.normalize_page(target)
        target_id = page_registry.page_id(page)
        if target_id not in page_registry.NAVIGABLE_PAGES:
            return "目标页面不存在。可用页面：新建实验、数据识别、实验档案、工作台、语音实验台。"
        self.page = page
        self.pending_page = target_id
        now = time.monotonic()
        duplicate = (
            target_id == self.last_nav_target and now - self.last_nav_at < 2.5
        )
        self.last_nav_target = target_id
        self.last_nav_at = now
        logger.info(
            "doubao open_page target=%s duplicate=%s reason=%s",
            target_id,
            duplicate,
            reason[:60],
        )
        if not duplicate:
            await self._ui(
                {
                    "type": "navigate",
                    "page": target_id,
                    "label": str(page.get("label") or ""),
                    "path": str(page.get("path") or ""),
                    "reason": reason,
                }
            )
        if self.response_active:
            self.config_dirty = True
        else:
            await self._push_session_config()
        return page_registry.open_page_result(target_id)

    async def _tool_set_theme(self, target: str) -> str:
        """把主题切换指令下发给浏览器，浏览器用原生 View Transition 切换深浅色。"""
        target = target if target in ("dark", "light", "toggle") else "toggle"
        await self._ui({"type": "set_theme", "target": target})
        label = {"dark": "深色", "light": "浅色", "toggle": "主题"}[target]
        return f"已请求切换为{label}，浏览器会立即生效。"

    async def _tool_end_conversation(self) -> str:
        """请求结束对话：只发确认指令给浏览器，由用户二次确认后才真正关闭。"""
        now = time.monotonic()
        if now - self.last_end_at < 5.0:
            return "已请求用户确认结束对话，请等待用户确认。"
        self.last_end_at = now
        await self._ui({"type": "end_conversation"})
        return "已请求用户确认结束对话，请等待用户确认，不要重复请求。"

    async def _send_form_state(self, state: dict[str, Any]) -> None:
        await self._ui(
            {"type": "form_state", **page_registry.compact_form_state(state)}
        )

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
    ticket = issue_ticket(ctx, payload.page)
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
        "page": page_registry.normalize_page(payload.page),
        "expires_in": VOICE_TICKET_TTL_SECONDS,
    }


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


async def _pick_upstream_host(url: str, *, force: bool = False) -> str | None:
    """挑一个真正能建立 TCP 的上游地址；拿不到时回退旧缓存，否则返回 None。"""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host or _is_ip_literal(host):
        return None
    port = parts.port or (443 if parts.scheme in ("wss", "https") else 80)
    now = time.monotonic()
    cached = _upstream_host_cache.get(host)
    if cached and not force and now - cached[1] < DOUBAO_CONNECT_CACHE_SECONDS:
        return cached[0]

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return cached[0] if cached else None
    addresses: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in addresses:
            addresses.append(ip)
    if not addresses:
        return cached[0] if cached else None

    async def _probe(ip: str) -> bool:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), DOUBAO_CONNECT_PROBE
            )
        except Exception:  # noqa: BLE001 - 探测失败即视为不可用
            return False
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        return True

    flags = await asyncio.gather(*(_probe(ip) for ip in addresses))
    for ip, ok in zip(addresses, flags):
        if ok:
            _upstream_host_cache[host] = (ip, now)
            return ip
    logger.warning("doubao upstream: no reachable address among %s", addresses)
    # 探测全部失败时回退旧缓存（即使已过期），优先沿用上一次成功的地址。
    return cached[0] if cached else None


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
    voice = (websocket.query_params.get("voice") or DOUBAO_VOICE).strip()
    if voice not in VOICE_IDS:
        await websocket.close(code=4400, reason="unsupported voice")
        return
    try:
        speed = float(websocket.query_params.get("speed") or "1.25")
    except ValueError:
        speed = 1.25

    try:
        upstream_host = await _pick_upstream_host(DOUBAO_WS_URL)
        connect_host = {"host": upstream_host} if upstream_host else {}
        async with websocket_connect(
            DOUBAO_WS_URL,
            additional_headers={"X-Api-Key": DOUBAO_API_KEY},
            max_size=None,
            open_timeout=12,
            ping_interval=None,
            **connect_host,
        ) as upstream:
            bridge = DoubaoBridge(
                websocket,
                upstream,
                ctx,
                page=ticket.page,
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
