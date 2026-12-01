"""豆包桥连接生命周期的回归测试。

验证：上游断开时 run() 必须立即返回，并主动关闭浏览器侧 WebSocket，
而不是阻塞在 _read_browser 的 receive_text 上让会话僵死。
"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

import doubao_server  # noqa: E402
from fastapi import WebSocketDisconnect  # noqa: E402
from portal_client import VoiceContext  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402


class BlockingWebSocket:
    """浏览器侧一直连着、不发消息；close 时记录 code/reason 并解除阻塞。"""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed_code: int | None = None
        self.closed_reason: str | None = None
        self._block = asyncio.Event()

    async def send_json(self, payload: dict) -> None:
        self.sent.append(dict(payload))

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def receive_text(self) -> str:
        await self._block.wait()
        raise WebSocketDisconnect(code=1012, reason="upstream closed")

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_code = code
        self.closed_reason = reason
        self._block.set()


class UpstreamThatDrops:
    """先回 session.created 完成握手，再模拟上游断开。"""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self._recv = 0

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        self._recv += 1
        if self._recv == 1:
            return json.dumps(
                {"type": "session.created", "session": {"id": "sess-up"}},
                ensure_ascii=False,
            )
        raise ConnectionClosed(None, None)


def make_ctx() -> VoiceContext:
    return VoiceContext(
        portal_token="t",
        portal_api_base="http://127.0.0.1:8000",
        session_id="sess-life",
        user_id="u",
        display_name="测试员",
    )


class DoubaoBridgeLifecycleTest(unittest.TestCase):
    def test_upstream_disconnect_closes_browser_socket(self) -> None:
        """上游先断开时，run() 应在超时内返回并主动 close(1012)。"""

        async def scenario() -> None:
            ws = BlockingWebSocket()
            upstream = UpstreamThatDrops()
            bridge = doubao_server.DoubaoBridge(
                ws,
                upstream,
                make_ctx(),
                voice="zh_female_xiaohe_jupiter_bigtts",
                speed=1.0,
            )
            # 修复前的 gather 实现会在这里一直阻塞到超时。
            await asyncio.wait_for(bridge.run(), timeout=2.0)
            self.assertEqual(ws.closed_code, 1012)
            self.assertEqual(ws.closed_reason, "upstream closed")

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
