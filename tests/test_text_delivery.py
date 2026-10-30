from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


MODULE = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
    / "text_delivery.py"
)
SPEC = importlib.util.spec_from_file_location("text_delivery", MODULE)
text_delivery = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(text_delivery)


class TextDeliveryTests(unittest.TestCase):
    def test_short_reply_stays_in_one_inline_message(self):
        inline, document = text_delivery.prepare_text_delivery(" 你好呀 ")
        self.assertEqual(inline, "你好呀")
        self.assertIsNone(document)

    def test_exactly_four_hundred_characters_stays_inline(self):
        answer = "答" * 400
        inline, document = text_delivery.prepare_text_delivery(answer)
        self.assertEqual(inline, answer)
        self.assertIsNone(document)

    def test_normal_explanation_over_four_hundred_characters_stays_readable(self):
        answer = "详细方案" * 101
        inline, document = text_delivery.prepare_text_delivery(answer)
        self.assertEqual(inline, answer)
        self.assertIsNone(document)

    def test_large_report_has_useful_preview_and_complete_document(self):
        answer = '核查结论：接口正常。\n\n' + '详细记录。' * 2000
        inline, document = text_delivery.prepare_text_delivery(answer)
        self.assertTrue(inline.startswith('核查结论：接口正常。'))
        self.assertIn(answer, document)
        self.assertLessEqual(len(inline), 2000)

    def test_empty_reply_has_no_delivery(self):
        self.assertEqual(text_delivery.prepare_text_delivery("  "), ("", None))


if __name__ == "__main__":
    unittest.main()
