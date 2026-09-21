from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = (
    Path(__file__).resolve().parents[1]
    / "reference"
    / "astrbot_plugin_hapi_connector"
)
PACKAGE = "astrbot_plugin_hapi_connector"

package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package
sys.modules[f"{PACKAGE}.session_ops"] = types.ModuleType(f"{PACKAGE}.session_ops")
client_module = types.ModuleType(f"{PACKAGE}.hapi_client")
client_module.AsyncHapiClient = object
sys.modules[f"{PACKAGE}.hapi_client"] = client_module
sys.modules["aiohttp"] = types.ModuleType("aiohttp")

spec = importlib.util.spec_from_file_location(f"{PACKAGE}.file_ops", ROOT / "file_ops.py")
file_ops = importlib.util.module_from_spec(spec)
sys.modules[f"{PACKAGE}.file_ops"] = file_ops
assert spec.loader
spec.loader.exec_module(file_ops)


class FakeEvent:
    def __init__(self, segments):
        raw = types.SimpleNamespace(message=segments)
        self.message_obj = types.SimpleNamespace(message=[], raw_message=raw)

    @staticmethod
    def get_messages():
        return []


class EmojiFileOpsTests(unittest.TestCase):
    def test_extracts_object_raw_mface_as_gif_attachment(self):
        event = FakeEvent(
            [
                {
                    "type": "mface",
                    "data": {
                        "emoji_id": "abcdef0123456789",
                        "emoji_package_id": 1,
                        "key": "opaque",
                        "summary": "开心",
                    },
                }
            ]
        )

        sources = file_ops.extract_files_from_message(event)

        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["mimeType"], "image/gif")
        self.assertEqual(
            sources[0]["url"],
            "https://gxh.vip.qq.com/club/item/parcel/item/ab/abcdef0123456789/raw300.gif",
        )
        self.assertEqual(file_ops.extract_message_hints(event), ["[收到商城表情包：开心]"])

    def test_rejects_invalid_mface_identifier(self):
        event = FakeEvent(
            [{"type": "mface", "data": {"emoji_id": "../bad", "summary": "bad"}}]
        )
        self.assertEqual(file_ops.extract_files_from_message(event), [])

    def test_describes_standard_qq_face(self):
        event = FakeEvent(
            [
                {
                    "type": "face",
                    "data": {"id": "14", "raw": {"faceText": "微笑"}},
                }
            ]
        )
        self.assertEqual(file_ops.extract_message_hints(event), ["[收到QQ表情：微笑]"])


if __name__ == "__main__":
    unittest.main()
