"""语音 Agent 访问 ExpResin Portal API 的窄客户端。

Agent 不直接写数据库，也不复刻实验字段规则：
字段抽取、单位校验、缺失字段和实验创建始终由现有 FastAPI 负责。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx


class PortalError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class VoiceContext:
    portal_token: str
    portal_api_base: str
    session_id: str
    user_id: str
    participant_identity: str = ""
    display_name: str = "实验员"

    @classmethod
    def from_job_metadata(cls, raw: str) -> "VoiceContext":
        import json

        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError as exc:
            raise PortalError("语音房间缺少有效的会话上下文") from exc
        token = str(data.get("portal_token") or "").strip()
        session_id = str(data.get("session_id") or "").strip()
        api_base = str(data.get("portal_api_base") or "").rstrip("/")
        if not token or not session_id or not api_base:
            raise PortalError("语音房间上下文不完整")
        return cls(
            portal_token=token,
            portal_api_base=api_base,
            session_id=session_id,
            user_id=str(data.get("user_id") or ""),
            participant_identity=str(data.get("participant_identity") or ""),
            display_name=str(data.get("display_name") or "实验员"),
        )


class PortalClient:
    def __init__(self, ctx: VoiceContext, timeout: float = 30.0):
        self.ctx = ctx
        self.timeout = timeout

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.ctx.portal_token}",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self.ctx.portal_api_base}{path}"
        try:
            async with httpx.AsyncClient(timeout=timeout or self.timeout) as client:
                response = await client.request(
                    method,
                    url,
                    headers=self._headers,
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise PortalError(f"ExpResin 后端连接失败：{exc}") from exc
        if response.status_code >= 400:
            detail = ""
            try:
                body = response.json()
                raw_detail = body.get("detail") if isinstance(body, dict) else None
                if isinstance(raw_detail, str):
                    detail = raw_detail
                elif isinstance(raw_detail, dict):
                    detail = str(raw_detail.get("message") or "")
            except ValueError:
                detail = response.text[:160]
            raise PortalError(
                detail or f"ExpResin 接口返回 HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise PortalError("ExpResin 接口返回了非 JSON 内容") from exc
        if not isinstance(body, dict):
            raise PortalError("ExpResin 接口返回格式异常")
        return body

    async def session_exists(self, session_id: str) -> bool:
        """校验某个会话是否属于当前登录用户（页面切换时防止写入他人会话）。"""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        try:
            await self._request("GET", f"/portal/assistant/sessions/{sid}", timeout=15)
        except PortalError as exc:
            if exc.status_code == 404:
                return False
            raise
        return True

    async def get_state(self) -> dict[str, Any]:
        """并行取表单与缺失字段，避免串行多一次固定往返。"""
        form_task = self._request(
            "GET", f"/portal/assistant/sessions/{self.ctx.session_id}/form-state"
        )
        missing_task = self._request(
            "GET", f"/portal/assistant/sessions/{self.ctx.session_id}/missing-fields"
        )
        form, missing = await asyncio.gather(form_task, missing_task)
        return {
            "fields": form.get("fields") or [],
            "missing": missing.get("missing") or [],
            "deferred": missing.get("deferred") or [],
        }

    async def record_details(self, text: str) -> dict[str, Any]:
        """把用户的原始描述交给既有抽取接口，避免语音模型自行猜字段路径。"""
        clean = str(text or "").strip()
        if not clean:
            raise PortalError("没有可记录的内容")
        payload = await self._request(
            "POST",
            f"/portal/assistant/sessions/{self.ctx.session_id}/messages",
            json={"text": clean[:4000]},
            timeout=35,
        )
        return payload

    async def reason(self, question: str, focus: str | None = None) -> dict[str, Any]:
        clean = str(question or "").strip()
        if not clean:
            raise PortalError("没有需要分析的问题")
        return await self._request(
            "POST",
            f"/portal/assistant/sessions/{self.ctx.session_id}/reason",
            json={"question": clean[:2000], "focus": (focus or "")[:500] or None},
            timeout=75,
        )

    async def confirm(self, *, confirmed_by: str = "voice-lab") -> dict[str, Any]:
        """保留给下一阶段；当前 PoC 不向语音模型暴露最终创建动作。"""
        return await self._request(
            "POST",
            f"/portal/assistant/sessions/{self.ctx.session_id}/confirm",
            json={"confirmed_by": confirmed_by},
            timeout=120,
        )


def state_for_model(state: dict[str, Any], limit: int = 18) -> str:
    fields = [item for item in state.get("fields") or [] if str(item.get("value") or "").strip()]
    missing = state.get("missing") or []
    lines: list[str] = []
    for item in fields[:limit]:
        label = str(item.get("label") or item.get("field_path") or "字段")
        value = str(item.get("value") or "").strip()
        unit = str(item.get("unit") or "").strip()
        lines.append(f"{label}={value}{(' ' + unit) if unit else ''}")
    filled_text = "；".join(lines) if lines else "暂无已填字段"
    missing_text = "、".join(str(item.get("label") or "") for item in missing[:8]) or "无"
    return f"已填：{filled_text}\n仍缺：{missing_text}"
