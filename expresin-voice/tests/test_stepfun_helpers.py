from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

import stepfun_server as bridge  # noqa: E402
import pages as page_registry  # noqa: E402


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


class FakeUpstream:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


class StepFunBridgeStateTest(unittest.TestCase):
    def make_bridge(self):
        ctx = bridge.VoiceContext(
            portal_token="portal-token",
            portal_api_base="http://127.0.0.1:8000",
            session_id="sess-state",
            user_id="user-state",
        )
        ws = FakeWebSocket()
        upstream = FakeUpstream()
        state = bridge.StepFunBridge(ws, upstream, ctx)
        return state, ws, upstream

    def test_short_speech_turn_does_not_enter_thinking(self) -> None:
        state, ws, _ = self.make_bridge()

        async def scenario():
            await state._handle_upstream({"type": "input_audio_buffer.speech_started"})
            await state._handle_upstream({"type": "input_audio_buffer.speech_stopped"})

        asyncio.run(scenario())
        states = [item["state"] for item in ws.sent if item.get("type") == "state"]
        self.assertNotIn("thinking", states)
        self.assertEqual(states[-1], "listening")

    def test_echo_during_playback_does_not_cancel_response(self) -> None:
        state, ws, upstream = self.make_bridge()
        state.response_active = True
        state.response_id = "resp-playing"
        state.response_saw_audio = True

        async def scenario():
            await state._handle_upstream({"type": "input_audio_buffer.speech_started"})
            await state._handle_upstream({"type": "input_audio_buffer.speech_stopped"})

        asyncio.run(scenario())
        self.assertTrue(state.response_active)
        self.assertFalse(state.pending_barge_in)
        self.assertFalse([item for item in upstream.sent if item.get("type") == "response.cancel"])
        states = [item["state"] for item in ws.sent if item.get("type") == "state"]
        self.assertNotIn("thinking", states)
        self.assertNotIn("listening", states)

    def test_long_speech_turn_still_enters_thinking(self) -> None:
        state, ws, _ = self.make_bridge()

        async def scenario():
            await state._handle_upstream({"type": "input_audio_buffer.speech_started"})
            state.speech_started_at = time.monotonic() - 0.35
            await state._handle_upstream({"type": "input_audio_buffer.speech_stopped"})

        asyncio.run(scenario())
        states = [item["state"] for item in ws.sent if item.get("type") == "state"]
        self.assertEqual(states[-1], "thinking")

    def test_cancelled_response_returns_to_listening(self) -> None:
        state, ws, _ = self.make_bridge()
        state.response_active = True
        state.response_id = "resp-cancel"

        async def scenario():
            await state._handle_upstream(
                {
                    "type": "response.done",
                    "response": {"id": "resp-cancel", "status": "cancelled"},
                }
            )

        asyncio.run(scenario())
        self.assertFalse(state.response_active)
        states = [item["state"] for item in ws.sent if item.get("type") == "state"]
        self.assertEqual(states[-1], "listening")

    def test_stale_response_done_is_ignored(self) -> None:
        state, ws, _ = self.make_bridge()
        state.response_active = True
        state.response_id = "resp-new"

        async def scenario():
            await state._handle_upstream(
                {
                    "type": "response.done",
                    "response": {"id": "resp-old", "status": "cancelled"},
                }
            )

        asyncio.run(scenario())
        self.assertTrue(state.response_active)
        self.assertFalse([item for item in ws.sent if item.get("type") == "state"])

    def test_late_audio_after_cancel_is_dropped(self) -> None:
        state, ws, _ = self.make_bridge()
        state.response_active = False

        async def scenario():
            await state._handle_upstream(
                {"type": "response.audio.delta", "delta": "AAAA", "item_id": "item-1"}
            )

        asyncio.run(scenario())
        self.assertFalse([item for item in ws.sent if item.get("type") == "audio"])

    def test_browser_cancel_marks_response_inactive(self) -> None:
        state, _, upstream = self.make_bridge()
        state.response_active = True

        async def scenario():
            await state._handle_browser({"type": "cancel"})

        asyncio.run(scenario())
        self.assertFalse(state.response_active)
        self.assertEqual(upstream.sent[-1], {"type": "response.cancel"})


class StepFunHelpersTest(unittest.TestCase):
    def test_session_payload_uses_pcm16_and_server_vad(self) -> None:
        payload = bridge._session_payload()
        session = payload["session"]
        self.assertEqual(payload["type"], "session.update")
        self.assertEqual(session["input_audio_format"], "pcm16")
        self.assertEqual(session["output_audio_format"], "pcm16")
        self.assertEqual(session["turn_detection"]["type"], "server_vad")
        names = [item["function"]["name"] for item in session["tools"]]
        self.assertEqual(
            names,
            [
                "get_experiment_status",
                "record_experiment_details",
                "ask_deepseek",
                "open_page",
                "set_theme",
                "end_conversation",
            ],
        )

    def test_pages_without_form_only_expose_read_only_tools(self) -> None:
        page = page_registry.normalize_page("archive")
        payload = bridge._session_payload(page=page)
        names = [item["function"]["name"] for item in payload["session"]["tools"]]
        self.assertEqual(names, ["ask_deepseek", "open_page", "set_theme", "end_conversation"])
        self.assertIn("实验档案", payload["session"]["instructions"])

    def test_jarvis_page_forbids_claiming_a_form(self) -> None:
        page = page_registry.normalize_page("jarvis")
        instructions = bridge._instructions(page)
        self.assertIn("语音台的草稿", instructions)
        self.assertIn("没有", instructions)

    def test_compact_form_state_drops_empty_values_and_limits(self) -> None:
        state = bridge.compact_form_state(
            {
                "fields": [
                    {"label": "温度", "value": "80", "unit": "℃"},
                    {"label": "空字段", "value": ""},
                ],
                "missing": [{"label": "实验名称"}],
                "deferred": [{"label": "备注"}],
            }
        )
        self.assertEqual(len(state["fields"]), 1)
        self.assertEqual(state["fields"][0]["label"], "温度")
        self.assertEqual(state["missing"][0]["label"], "实验名称")
        self.assertEqual(state["deferred"][0]["label"], "备注")

    def test_parse_tool_arguments_fails_closed(self) -> None:
        self.assertEqual(bridge._parse_tool_arguments('{"details":"80度"}'), {"details": "80度"})
        self.assertEqual(bridge._parse_tool_arguments("not-json"), {})
        self.assertEqual(bridge._parse_tool_arguments(None), {})

    def test_ticket_is_one_time_and_consumed(self) -> None:
        ctx = bridge.VoiceContext(
            portal_token="portal-token",
            portal_api_base="http://127.0.0.1:8000",
            session_id="sess-1",
            user_id="user-1",
        )
        ticket = bridge.issue_ticket(ctx, page="setup")
        consumed = bridge.consume_ticket(ticket)
        self.assertEqual(consumed.ctx.session_id, "sess-1")
        self.assertEqual(consumed.page["id"], "setup")
        self.assertIsNone(bridge.consume_ticket(ticket))

    def test_status_describes_stepfun_transport(self) -> None:
        status = bridge.voice_status()
        self.assertEqual(status["provider"], "stepfun")
        self.assertEqual(status["transport"], "websocket-pcm16")
        self.assertIn("missing_env", status)
        self.assertGreaterEqual(len(status["voices"]), 6)

    def test_session_payload_accepts_selected_voice(self) -> None:
        payload = bridge._session_payload("elegantgentle-female")
        self.assertEqual(payload["session"]["voice"], "elegantgentle-female")

    def test_voice_options_use_official_ids(self) -> None:
        expected = {
            "linjiajiejie",
            "elegantgentle-female",
            "livelybreezy-female",
            "zhixingjiejie",
            "qingchunshaonv",
            "wenrounansheng",
            "cixingnansheng",
        }
        self.assertEqual({item["id"] for item in bridge.VOICE_OPTIONS}, expected)

    def test_instructions_cover_async_delegation(self) -> None:
        instructions = bridge._instructions()
        self.assertIn("accepted", instructions)
        self.assertIn("system", instructions)
        self.assertIn("后台任务", instructions)

    def test_async_delegation_grace_is_bounded(self) -> None:
        self.assertGreaterEqual(bridge.STEPFUN_ASYNC_GRACE_MS, 300)
        self.assertLessEqual(bridge.STEPFUN_ASYNC_GRACE_MS, 5000)


if __name__ == "__main__":
    unittest.main()
