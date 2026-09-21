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

    def test_reply_over_four_hundred_characters_becomes_document(self):
        answer = "详细方案" * 101
        inline, document = text_delivery.prepare_text_delivery(answer)
        self.assertEqual(inline, text_delivery.LONG_REPLY_NOTICE)
        self.assertIn(answer, document)
        self.assertLessEqual(len(inline), 400)

    def test_empty_reply_has_no_delivery(self):
        self.assertEqual(text_delivery.prepare_text_delivery("  "), ("", None))


if __name__ == "__main__":
    unittest.main()
