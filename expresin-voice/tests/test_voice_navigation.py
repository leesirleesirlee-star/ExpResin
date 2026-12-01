"""语音跳页：明确命令的确定性兜底、会话配置与重复事件收敛。"""

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doubao_server
import pages
from test_voice_bargein import FakeUpstream, FakeWebSocket, make_ctx, ui_events


class NavigationIntentTest(unittest.TestCase):
    def test_explicit_commands_map_to_pages(self) -> None:
        cases = {
            "请带我去新建实验页": "setup",
            "帮我打开数据识别页面": "recognize",
            "跳到实验档案": "archive",
            "回到工作台": "home",
            "切换到语音实验台": "jarvis",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pages.detect_navigation_intent(text), expected)

    def test_questions_and_negations_do_not_navigate(self) -> None:
        cases = (
            "新建实验页在哪里",
            "怎么打开实验档案",
            "不要打开新建实验页",
            "不用跳转到工作台",
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(pages.detect_navigation_intent(text), "")


class DoubaoNavigationBridgeTest(unittest.TestCase):
    def make_bridge(self):
        ws = FakeWebSocket()
        upstream = FakeUpstream()
        bridge = doubao_server.DoubaoBridge(
            ws,
            upstream,
            make_ctx(),
            voice="zh_female_xiaohe_jupiter_bigtts",
            speed=1.0,
            page="jarvis",
        )
        bridge.session_id = "session-nav"
        return bridge, ws, upstream

    def test_final_transcript_navigates_even_without_tool_call(self) -> None:
        bridge, ws, _ = self.make_bridge()

        asyncio.run(
            bridge._handle_upstream(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "请带我去新建实验页",
                }
            )
        )

        navigate = ui_events(ws, "navigate")
        self.assertEqual(len(navigate), 1)
        self.assertEqual(navigate[0]["page"], "setup")
        self.assertEqual(ui_events(ws, "state")[-1]["state"], "thinking")

    def test_session_update_carries_id_and_open_page(self) -> None:
        bridge, _, upstream = self.make_bridge()

        asyncio.run(bridge._push_session_config())

        update = [item for item in upstream.sent if item.get("type") == "session.update"][-1]
        self.assertEqual(update["session"]["id"], "session-nav")
        names = [tool["name"] for tool in update["session"]["tools"]]
        self.assertIn("open_page", names)

    def test_duplicate_open_page_sends_one_navigate(self) -> None:
        bridge, ws, _ = self.make_bridge()

        async def scenario():
            await bridge._tool_open_page("setup", "first")
            await bridge._tool_open_page("setup", "second")

        asyncio.run(scenario())

        self.assertEqual(len(ui_events(ws, "navigate")), 1)


if __name__ == "__main__":
    unittest.main()
