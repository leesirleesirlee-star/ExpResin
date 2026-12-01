from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

import doubao_server  # noqa: E402
import stepfun_server  # noqa: E402
from portal_client import VoiceContext  # noqa: E402


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def send_json(self, payload: dict) -> None:
        self.sent.append(dict(payload))


class FakeUpstream:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


def make_ctx() -> VoiceContext:
    return VoiceContext(
        portal_token="portal-token",
        portal_api_base="http://127.0.0.1:8000",
        session_id="sess-barge",
        user_id="user-barge",
        display_name="测试员",
    )


def ui_events(ws: FakeWebSocket, kind: str) -> list[dict]:
    return [item for item in ws.sent if item.get("type") == kind]


class DoubaoBargeInTest(unittest.TestCase):
    def make_bridge(self) -> tuple[doubao_server.DoubaoBridge, FakeWebSocket, FakeUpstream]:
        ws = FakeWebSocket()
        upstream = FakeUpstream()
        bridge = doubao_server.DoubaoBridge(
            ws,
            upstream,
            make_ctx(),
            voice="zh_female_xiaohe_jupiter_bigtts",
            speed=1.0,
        )
        return bridge, ws, upstream

    def test_browser_cancel_clears_playback_and_marks_response(self) -> None:
        bridge, ws, upstream = self.make_bridge()
        bridge.response_active = True
        bridge.response_id = "resp-1"

        asyncio.run(bridge._handle_browser({"type": "cancel", "response_id": "resp-1"}))

        self.assertFalse(bridge.response_active)
        self.assertTrue(bridge._is_canceled("resp-1"))
        clears = ui_events(ws, "audio_clear")
        self.assertEqual(clears[-1]["response_id"], "resp-1")
        self.assertIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_audio_after_cancel_is_not_replayed(self) -> None:
        bridge, ws, _ = self.make_bridge()
        bridge.response_active = True
        bridge.response_id = "resp-2"
        asyncio.run(bridge._handle_browser({"type": "cancel", "response_id": "resp-2"}))
        ws.sent.clear()

        async def scenario():
            # 上游没来得及停下，仍在发 started/delta：桥必须静默丢弃。
            await bridge._handle_upstream(
                {"type": "response.output_audio.started", "response_id": "resp-2"}
            )
            await bridge._handle_upstream(
                {
                    "type": "response.output_audio.delta",
                    "response_id": "resp-2",
                    "delta": "AAAA",
                }
            )

        asyncio.run(scenario())
        self.assertFalse(bridge.response_active)
        self.assertEqual(ui_events(ws, "audio"), [])
        self.assertEqual(ui_events(ws, "state"), [])

    def test_legacy_native_barge_in_clears_immediately_without_client_cancel(self) -> None:
        """1.2 官方 demo：ASR 首字到达就清播放队列，无需再发 response.cancel。"""
        bridge, ws, upstream = self.make_bridge()
        bridge.native_response_events = False
        bridge.response_active = True
        bridge.response_id = "resp-3"
        # 特意放在上一版的 450ms 预热窗口内：原生打断不应被人为门槛吞掉。
        bridge.first_audio_at = time.monotonic() - 0.05

        asyncio.run(
            bridge._handle_upstream(
                {"type": "conversation.item.input_audio_transcription.started"}
            )
        )

        self.assertFalse(bridge.response_active)
        self.assertTrue(bridge._is_canceled("resp-3"))
        self.assertEqual(ui_events(ws, "audio_clear")[-1]["response_id"], "resp-3")
        self.assertNotIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_seed_realtime_uses_native_response_state_events(self) -> None:
        """1.3 原生状态机：created 开播，canceled 清队列，不能从 ASR 推断。"""
        bridge, ws, upstream = self.make_bridge()
        bridge.native_response_events = True

        async def scenario():
            await bridge._handle_upstream(
                {"type": "response.created", "question_id": "question-native"}
            )
            await bridge._handle_upstream(
                {"type": "response.canceled", "question_id": "question-native"}
            )

        asyncio.run(scenario())

        states = ui_events(ws, "state")
        self.assertEqual([item["state"] for item in states], ["speaking", "listening"])
        self.assertEqual(len(ui_events(ws, "audio_clear")), 1)
        self.assertNotIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_seed_realtime_tts_id_does_not_break_native_turn(self) -> None:
        """created/canceled 用 question_id，TTS 用另一个 response_id 时仍须正常播放。"""
        bridge, ws, _ = self.make_bridge()
        bridge.native_response_events = True

        async def scenario():
            await bridge._handle_upstream(
                {"type": "response.created", "question_id": "question-1"}
            )
            await bridge._handle_upstream(
                {"type": "response.output_audio.started", "response_id": "resp-tts-1"}
            )
            await bridge._handle_upstream(
                {
                    "type": "response.output_audio.delta",
                    "response_id": "resp-tts-1",
                    "delta": "AAAA",
                }
            )
            await bridge._handle_upstream(
                {"type": "response.canceled", "question_id": "question-1"}
            )
            await bridge._handle_upstream(
                {
                    "type": "response.output_audio.delta",
                    "response_id": "resp-tts-1",
                    "delta": "AAAA",
                }
            )

        asyncio.run(scenario())

        audio = ui_events(ws, "audio")
        self.assertEqual(len(audio), 1)
        self.assertEqual(audio[0]["response_id"], "question-1")
        self.assertEqual(ui_events(ws, "audio_clear")[-1]["response_id"], "question-1")

    def test_seed_realtime_asr_event_does_not_cancel_playback(self) -> None:
        bridge, ws, upstream = self.make_bridge()
        bridge.native_response_events = True
        bridge.response_active = True
        bridge.response_id = "resp-native"
        bridge.first_audio_at = time.monotonic() - 1.0

        asyncio.run(
            bridge._handle_upstream(
                {"type": "conversation.item.input_audio_transcription.started"}
            )
        )

        self.assertTrue(bridge.response_active)
        self.assertEqual(ui_events(ws, "audio_clear"), [])
        self.assertNotIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_page_update_is_deferred_while_speaking(self) -> None:
        bridge, _, upstream = self.make_bridge()
        bridge.page = doubao_server.page_registry.normalize_page("jarvis")
        bridge.response_active = True
        bridge.response_id = "resp-4"

        asyncio.run(bridge._apply_page({"id": "setup"}, "sess-barge"))

        self.assertTrue(bridge.config_dirty)
        self.assertNotIn("session.update", [item.get("type") for item in upstream.sent])

        bridge.response_active = False
        asyncio.run(bridge._flush_session_config())
        self.assertFalse(bridge.config_dirty)
        self.assertIn("session.update", [item.get("type") for item in upstream.sent])


class StepFunBargeInTest(unittest.TestCase):
    def make_bridge(self) -> tuple[stepfun_server.StepFunBridge, FakeWebSocket, FakeUpstream]:
        ws = FakeWebSocket()
        upstream = FakeUpstream()
        bridge = stepfun_server.StepFunBridge(ws, upstream, make_ctx())
        return bridge, ws, upstream

    def test_confirmed_barge_in_clears_and_cancels(self) -> None:
        bridge, ws, upstream = self.make_bridge()
        bridge.response_active = True
        bridge.response_id = "resp-step"
        bridge.response_saw_audio = True
        bridge.user_speaking = True
        bridge.pending_barge_in = True

        asyncio.run(bridge._confirm_barge_in())

        self.assertFalse(bridge.response_active)
        clears = ui_events(ws, "audio_clear")
        self.assertEqual(clears[-1]["response_id"], "resp-step")
        self.assertEqual(upstream.sent[-1]["type"], "response.cancel")

    def test_speaking_state_carries_response_id(self) -> None:
        bridge, ws, _ = self.make_bridge()
        bridge.response_active = True
        bridge.response_id = "resp-meta"

        async def scenario():
            await bridge._handle_upstream(
                {
                    "type": "response.audio.delta",
                    "delta": "AAAA",
                    "item_id": "item-1",
                }
            )

        asyncio.run(scenario())
        states = ui_events(ws, "state")
        self.assertEqual(states[-1]["state"], "speaking")
        self.assertEqual(states[-1]["response_id"], "resp-meta")
        audio = ui_events(ws, "audio")
        self.assertEqual(audio[-1]["response_id"], "resp-meta")


if __name__ == "__main__":
    unittest.main()
