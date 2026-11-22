from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

from portal_client import PortalClient, VoiceContext, state_for_model  # noqa: E402


class VoiceContextTest(unittest.TestCase):
    def test_round_trip_job_metadata(self) -> None:
        raw = json.dumps(
            {
                "portal_token": "portal-token",
                "portal_api_base": "http://127.0.0.1:8000",
                "session_id": "sess-1",
                "user_id": "user-1",
                "participant_identity": "voice_user_user-1",
                "display_name": "林同学",
            },
            ensure_ascii=False,
        )
        ctx = VoiceContext.from_job_metadata(raw)
        self.assertEqual(ctx.session_id, "sess-1")
        self.assertEqual(ctx.participant_identity, "voice_user_user-1")
        self.assertEqual(ctx.display_name, "林同学")
        self.assertEqual(PortalClient(ctx).ctx.portal_token, "portal-token")

    def test_incomplete_metadata_fails_closed(self) -> None:
        with self.assertRaises(Exception):
            VoiceContext.from_job_metadata('{"session_id":"sess-1"}')

    def test_state_for_model_is_speech_sized(self) -> None:
        state = {
            "fields": [
                {"label": "实验名称", "value": "环氧树脂对照组", "unit": ""},
                {"label": "温度", "value": "80", "unit": "℃"},
                {"label": "空字段", "value": ""},
            ],
            "missing": [{"label": "实验类型"}, {"label": "实验日期"}],
        }
        text = state_for_model(state)
        self.assertIn("实验名称=环氧树脂对照组", text)
        self.assertIn("温度=80 ℃", text)
        self.assertNotIn("空字段", text)
        self.assertIn("仍缺：实验类型、实验日期", text)


if __name__ == "__main__":
    unittest.main()
