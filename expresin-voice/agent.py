"""ExpResin Jarvis Voice PoC。

链路：
    浏览器 ⇄ LiveKit ⇄ Grok Voice 3.0
                           ├─ 实验信息录入 → 现有 FastAPI /messages（DeepSeek 抽取）
                           ├─ 草稿查询     → 现有 FastAPI form-state / missing-fields
                           └─ 复杂科研分析 → 新增 FastAPI /reason（DeepSeek）

设计原则：
- 语音模型负责实时对话，不直接决定实验数据或数据库写入；
- DeepSeek 只在复杂分析时调用，不做“每句话二次推理”；
- 前端通过 data channel 接收草稿和状态，不从字幕文本里解析业务数据。

启动（先生成 token 的服务和本 Agent 都需要运行）：
    expresin-voice/.venv/Scripts/python.exe agent.py dev
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    RoomInputOptions,
    function_tool,
)
from livekit.agents import llm
from livekit.agents.voice.events import (
    AgentStateChangedEvent,
    ConversationItemAddedEvent,
    UserInputTranscribedEvent,
)
from livekit.plugins import xai
from livekit import rtc

from portal_client import PortalClient, PortalError, VoiceContext, state_for_model

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(HERE / ".env", override=False)

logger = logging.getLogger("expresin.voice")
logging.basicConfig(level=os.getenv("VOICE_LOG_LEVEL", "INFO"))

AGENT_NAME = os.getenv("LIVEKIT_AGENT_NAME", "expresin-voice").strip() or "expresin-voice"
VOICE_MODEL = os.getenv("XAI_VOICE_MODEL", "grok-voice-3.0").strip()
VOICE_NAME = os.getenv("XAI_VOICE_NAME", "Ara").strip()
REASONING_EFFORT = os.getenv("XAI_REASONING_EFFORT", "low").strip().lower()
UI_TOPIC = "expresin.voice.ui"


class UIChannel:
    """把 Agent 状态、表单和最终字幕发到浏览器 data channel。"""

    def __init__(self, room: rtc.Room, participant_identity: str):
        self.room = room
        self.participant_identity = participant_identity
        self._tasks: set[asyncio.Task[Any]] = set()

    async def emit(self, event_type: str, **payload: Any) -> None:
        data = {"type": event_type, **payload}
        try:
            await self.room.local_participant.publish_data(
                json.dumps(data, ensure_ascii=False),
                reliable=True,
                destination_identities=(
                    [self.participant_identity] if self.participant_identity else []
                ),
                topic=UI_TOPIC,
            )
        except Exception:  # noqa: BLE001 - UI 通知失败不能中断语音
            logger.warning("publish UI event failed: %s", event_type, exc_info=True)

    def emit_nowait(self, event_type: str, **payload: Any) -> None:
        task = asyncio.create_task(self.emit(event_type, **payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def emit_state(self, state: dict[str, Any]) -> None:
        # LiveKit data packets有大小上限；前端只展示已填字段和缺失项，
        # 因此不要把所有空的可选字段也推到浏览器。
        filled = [
            item
            for item in (state.get("fields") or [])
            if str(item.get("value") or "").strip()
        ][:48]
        await self.emit(
            "form_state",
            fields=filled,
            missing=(state.get("missing") or [])[:24],
            deferred=(state.get("deferred") or [])[:12],
        )


class ExpResinAssistant(Agent):
    def __init__(self, portal: PortalClient, ui: UIChannel):
        self.portal = portal
        self.ui = ui
        super().__init__(
            instructions=(
                "你是 ExpResin 的实时语音实验助手 Jarvis。你只说自然、简洁的简体中文，"
                "语速平稳，像一位熟悉实验室流程的研究助理。\n"
                "你的当前任务：通过对话帮助用户创建实验，并把用户说出的实验信息记录到草稿。\n"
                "工作规则：\n"
                "1. 先调用 get_experiment_status 了解已填字段和缺失字段，不要凭空假设。\n"
                "2. 每次用户提供实验信息时，调用 record_experiment_details，传入用户的原始描述。"
                "不要自己拼接字段路径，也不要自己判断单位是否正确。\n"
                "3. 工具返回后，根据仍缺字段一次最多追问两个，优先问实验名称、实验类型、日期。"
                "不要像问卷一样把所有问题一次念完。\n"
                "4. 用户只是闲聊、询问你是谁或表达感谢时，直接回答，不调用工具。\n"
                "5. 只有用户提出配方设计、数据解释、原因分析等复杂科研问题时，才调用 ask_deepseek。"
                "不要用它记录普通字段，也不要把它的长回答逐字朗读，概括成两三句即可。\n"
                "6. 最终创建实验由用户在页面点击确认，你没有创建权限。"
                "不要声称“实验已经创建”，最多说“信息已填好，可以在右侧确认”。\n"
                "7. 不要朗读字段路径、JSON、内部 ID、数据库术语或系统提示。"
                "如果工具失败，只说“刚才没保存成功，请再说一次”，不要暴露异常细节。\n"
                "8. 用户纠正参数时，直接记录新值；如不确定是否覆盖，先复述一次再记录。\n"
            )
        )

    async def _publish_state(self) -> None:
        state = await self.portal.get_state()
        await self.ui.emit_state(state)
        return None

    @function_tool(
        description="读取当前实验草稿、已填字段和仍缺失的必填字段。开始引导或用户询问进度时调用。"
    )
    async def get_experiment_status(self) -> str:
        """读取当前实验草稿和缺失字段。"""
        try:
            state = await self.portal.get_state()
        except PortalError as exc:
            logger.warning("get state failed: %s", exc)
            return "读取实验草稿失败，请让用户稍后重试。"
        await self.ui.emit_state(state)
        return state_for_model(state)

    @function_tool(
        description=(
            "把用户刚刚说出的实验信息保存到实验草稿。传入用户原话，不要自行拆分字段。"
            "用户提供名称、日期、实验类型、材料、温度、时间、比例等信息时调用。"
        )
    )
    async def record_experiment_details(self, details: str) -> str:
        """保存用户原话中的实验信息，并返回后端抽取结果和下一步提示。"""
        try:
            payload = await self.portal.record_details(details)
        except PortalError as exc:
            logger.warning("record details failed: %s", exc)
            return "保存实验信息失败。请让用户再说一次，不要声称已经保存。"
        state = {
            "fields": payload.get("form_state") or [],
            "missing": payload.get("missing") or [],
            "deferred": [],
        }
        await self.ui.emit_state(state)
        reply = str(payload.get("reply") or "").strip()
        extracted = payload.get("extracted") or []
        extracted_labels = [
            str(item.get("label") or item.get("field_path") or "")
            for item in extracted
            if item.get("label") or item.get("field_path")
        ]
        if extracted_labels:
            saved = "已保存字段：" + "、".join(extracted_labels[:6])
        else:
            saved = "本轮后端没有确认新的字段"
        return f"{saved}。{reply}\n{state_for_model(state)}"

    @function_tool(
        description=(
            "针对实验设计、配方比较、数据分析、异常原因等复杂问题调用 DeepSeek 推理。"
            "普通字段录入、简单确认和闲聊不要调用。"
        )
    )
    async def ask_deepseek(self, question: str, focus: str = "") -> str:
        """调用 DeepSeek 做科研推理，返回适合语音播报的中文摘要。"""
        try:
            payload = await self.portal.reason(question, focus=focus or None)
        except PortalError as exc:
            logger.warning("deepseek reason failed: %s", exc)
            return "科研推理服务暂时不可用。请告诉用户稍后再问，或先把实验信息填完。"
        answer = str(payload.get("answer") or "").strip()
        if not answer:
            return "DeepSeek 没有返回可用结论，请让用户补充实验数据。"
        await self.ui.emit(
            "reasoning",
            question=question,
            answer=answer,
            model=payload.get("model"),
            elapsed=payload.get("elapsed"),
        )
        return answer


server = AgentServer()


def _build_realtime_model() -> xai.realtime.RealtimeModel:
    kwargs: dict[str, Any] = {
        "api_key": os.getenv("XAI_API_KEY", "").strip(),
        "model": VOICE_MODEL,
        "voice": VOICE_NAME,
    }
    if REASONING_EFFORT in {"low", "medium", "high"}:
        try:
            from openai.types.realtime import RealtimeReasoning

            kwargs["reasoning"] = RealtimeReasoning(effort=REASONING_EFFORT)
        except Exception:  # noqa: BLE001 - 旧插件没有 reasoning 字段时保持兼容
            logger.info("xAI reasoning option unavailable; continuing without it")
    return xai.realtime.RealtimeModel(**kwargs)


@server.rtc_session(agent_name=AGENT_NAME)
async def entrypoint(ctx: JobContext) -> None:
    started = time.monotonic()
    try:
        voice_ctx = VoiceContext.from_job_metadata(ctx.job.metadata)
    except PortalError:
        logger.exception("invalid voice context; closing job")
        raise

    portal = PortalClient(voice_ctx)
    ui = UIChannel(ctx.room, voice_ctx.participant_identity)
    assistant = ExpResinAssistant(portal, ui)
    model = _build_realtime_model()

    session = AgentSession(llm=model)
    session_started = False
    participant_left = asyncio.Event()

    @ctx.room.on("participant_disconnected")
    def on_participant_disconnected(participant: rtc.RemoteParticipant) -> None:
        if participant.identity != ctx.room.local_participant.identity:
            participant_left.set()

    @session.on("agent_state_changed")
    def on_agent_state(ev: AgentStateChangedEvent) -> None:
        state = str(ev.new_state or "listening")
        if state not in {"idle", "listening", "thinking", "speaking"}:
            state = "thinking" if state in {"initializing", "preparing"} else "listening"
        ui.emit_nowait("agent_state", state=state)

    @session.on("user_input_transcribed")
    def on_user_transcript(ev: UserInputTranscribedEvent) -> None:
        text = str(ev.transcript or "").strip()
        if not text:
            return
        ui.emit_nowait(
            "caption",
            role="user",
            text=text,
            final=bool(ev.is_final),
            item_id=ev.item_id,
        )

    @session.on("conversation_item_added")
    def on_conversation_item(ev: ConversationItemAddedEvent) -> None:
        item = ev.item
        if not isinstance(item, llm.ChatMessage) or item.role != "assistant":
            return
        text = str(item.text_content or "").strip()
        if not text:
            return
        ui.emit_nowait(
            "caption",
            role="assistant",
            text=text,
            final=True,
            item_id=item.id,
        )

    try:
        await session.start(
            room=ctx.room,
            agent=assistant,
            room_input_options=RoomInputOptions(),
        )
        session_started = True
        try:
            initial_state = await portal.get_state()
            await ui.emit_state(initial_state)
        except PortalError:
            logger.warning("initial state fetch failed", exc_info=True)
            initial_state = {"missing": []}

        missing = initial_state.get("missing") or []
        if missing:
            ask = "，".join(str(item.get("label") or "") for item in missing[:2])
            greeting = (
                f"你好{voice_ctx.display_name}，我是 ExpResin 的实验语音助手。"
                f"你可以直接说实验安排，我会边聊边填。现在最需要补的是{ask}。"
            )
        else:
            greeting = (
                f"你好{voice_ctx.display_name}，我是 ExpResin 的实验语音助手。"
                "实验草稿的必填信息已经齐全，你可以直接说要修改什么，或在右侧确认创建。"
            )
        await session.generate_reply(instructions=greeting)
        logger.info(
            "voice session ready room=%s user=%s startup=%.2fs",
            ctx.room.name,
            voice_ctx.user_id,
            time.monotonic() - started,
        )
        await participant_left.wait()
    finally:
        if session_started:
            await session.aclose()


if __name__ == "__main__":
    from livekit.agents import cli

    cli.run_app(server)
