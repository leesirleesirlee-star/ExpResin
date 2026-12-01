"""豆包 1.2 上行 PCM 快速打断的回归测试。"""

import asyncio
import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doubao_server
from test_voice_bargein import FakeUpstream, FakeWebSocket, make_ctx, ui_events


class DoubaoPcmBargeInTest(unittest.TestCase):
    def make_bridge(self, *, native: bool = False):
        ws = FakeWebSocket()
        upstream = FakeUpstream()
        bridge = doubao_server.DoubaoBridge(
            ws,
            upstream,
            make_ctx(),
            voice="zh_female_xiaohe_jupiter_bigtts",
            speed=1.0,
        )
        bridge.native_response_events = native
        bridge.response_active = True
        bridge.response_id = "resp-pcm"
        return bridge, ws, upstream

    @staticmethod
    def frame(sample: int) -> str:
        return base64.b64encode(int(sample).to_bytes(2, "little", signed=True) * 320).decode("ascii")

    def test_voice_stops_playback_before_asr_event(self) -> None:
        """1.2 实测 ASR 可能晚于 TTS 结束，必须由上行 PCM 先触发打断。"""
        bridge, ws, upstream = self.make_bridge()

        async def scenario():
            for _ in range(4):
                await bridge._handle_browser({"type": "audio", "audio": self.frame(2000)})

        asyncio.run(scenario())

        self.assertFalse(bridge.response_active)
        self.assertEqual(ui_events(ws, "audio_clear")[-1]["response_id"], "resp-pcm")
        self.assertIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_noise_does_not_interrupt(self) -> None:
        bridge, ws, upstream = self.make_bridge()

        async def scenario():
            for _ in range(12):
                await bridge._handle_browser({"type": "audio", "audio": self.frame(32)})

        asyncio.run(scenario())

        self.assertTrue(bridge.response_active)
        self.assertEqual(ui_events(ws, "audio_clear"), [])
        self.assertNotIn("response.cancel", [item.get("type") for item in upstream.sent])

    def test_seed_realtime_never_uses_energy_fallback(self) -> None:
        bridge, ws, upstream = self.make_bridge(native=True)

        async def scenario():
            for _ in range(12):
                await bridge._handle_browser({"type": "audio", "audio": self.frame(2000)})

        asyncio.run(scenario())

        self.assertTrue(bridge.response_active)
        self.assertEqual(ui_events(ws, "audio_clear"), [])
        self.assertNotIn("response.cancel", [item.get("type") for item in upstream.sent])


if __name__ == "__main__":
    unittest.main()
