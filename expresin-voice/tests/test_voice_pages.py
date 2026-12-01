"""页面意识回归测试：页面画像、工具裁剪、措辞约束与 open_page。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

import pages  # noqa: E402


class PageRegistryTest(unittest.TestCase):
    def test_unknown_page_falls_back_to_generic_without_write_capability(self) -> None:
        page = pages.normalize_page({"id": "admin", "label": "管理员"})
        self.assertEqual(page["id"], "generic")
        self.assertEqual(page["label"], "管理员")
        self.assertFalse(page["can_record"])
        self.assertFalse(page["can_read_status"])
        self.assertEqual(
            pages.tools_for(page),
            ("ask_deepseek", "open_page", "set_theme", "end_conversation"),
        )

    def test_normalize_accepts_string_and_ignores_browser_labels(self) -> None:
        page = pages.normalize_page("SETUP")
        self.assertEqual(page["label"], "新建实验")
        forged = pages.normalize_page({"id": "setup", "label": "伪造页面"})
        self.assertEqual(forged["label"], "新建实验")
        self.assertTrue(forged["can_record"])

    def test_setup_exposes_form_tools_and_left_hand_form_wording(self) -> None:
        page = pages.normalize_page("setup")
        self.assertEqual(
            pages.tools_for(page),
            (
                "get_experiment_status",
                "record_experiment_details",
                "ask_deepseek",
                "open_page",
                "set_theme",
                "end_conversation",
            ),
        )
        instructions = pages.build_instructions(page)
        self.assertIn("左侧表单", instructions)
        # 左侧表单页面不允许再说“右侧表单”
        self.assertNotIn("右侧表单", instructions)

    def test_jarvis_page_declares_no_form(self) -> None:
        page = pages.normalize_page("jarvis")
        self.assertFalse(page["form_scope"] == "pre")
        instructions = pages.build_instructions(page)
        self.assertIn("语音台的草稿", instructions)
        self.assertIn("open_page", instructions)
        self.assertNotIn("左侧实验表单", instructions)

    def test_navigation_pages_are_stable(self) -> None:
        self.assertEqual(
            pages.NAVIGABLE_PAGES,
            ("setup", "recognize", "archive", "home", "jarvis"),
        )
        enum = pages.OPEN_PAGE_TOOL["parameters"]["properties"]["page"]["enum"]
        self.assertEqual(tuple(enum), pages.NAVIGABLE_PAGES)

    def test_open_page_result_points_at_real_layout(self) -> None:
        setup_text = pages.open_page_result("setup")
        self.assertIn("左侧实验表单", setup_text)
        archive_text = pages.open_page_result("archive")
        self.assertIn("没有实验录入表单", archive_text)

    def test_greeting_hint_never_promises_a_phantom_form(self) -> None:
        for page_id in pages.NAVIGABLE_PAGES:
            page = pages.normalize_page(page_id)
            hint = pages.greeting_hint(page)
            self.assertNotIn("右侧表单", hint)


if __name__ == "__main__":
    unittest.main()
