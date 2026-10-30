from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugin" / "astrbot_plugin_codex_qq_bridge"
PACKAGE = "astrbot_plugin_codex_qq_bridge"
MAIN = ROOT / "engine.py"


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package

astrbot = types.ModuleType("astrbot")
astrbot_api = types.ModuleType("astrbot.api")
astrbot_api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
astrbot.api = astrbot_api
sys.modules["astrbot"] = astrbot
sys.modules["astrbot.api"] = astrbot_api
sys.modules["aiohttp"] = types.ModuleType("aiohttp")


def extract_text_preview(content, max_len=0):
    inner = content.get("content") or {}
    data = inner.get("data") or {}
    if inner.get("type") == "codex" and data.get("type") == "tool-call":
        return data.get("message")
    return None


connector = types.ModuleType("astrbot_plugin_hapi_connector")
client_mod = types.ModuleType("astrbot_plugin_hapi_connector.hapi_client")
client_mod.AsyncHapiClient = object
connector.file_ops = types.SimpleNamespace()
connector.session_ops = types.SimpleNamespace()
connector.formatters = types.SimpleNamespace(extract_text_preview=extract_text_preview)
sys.modules["astrbot_plugin_hapi_connector"] = connector
sys.modules["astrbot_plugin_hapi_connector.hapi_client"] = client_mod

load_module(f"{PACKAGE}.store", "store.py")
runtime_mod = load_module(f"{PACKAGE}.bridge_runtime", "bridge_runtime.py")
CodexBridgeRuntime = runtime_mod.CodexBridgeRuntime


def codex_event(seq: int, data: dict) -> dict:
    return {
        "seq": seq,
        "content": {
            "role": "agent",
            "content": {"type": "codex", "data": data},
        },
    }


class PermissionReplyFilterTests(unittest.TestCase):
    def test_permission_tool_call_is_not_an_agent_reply(self):
        permission = codex_event(
            156,
            {
                "type": "tool-call",
                "name": "CodexPermission",
                "message": "允许我查询 HAPI 会话管理工具吗？",
            },
        )
        self.assertEqual(CodexBridgeRuntime._best_agent_text([permission]), "")

    def test_permission_followed_by_ready_does_not_finish_the_turn(self):
        permission = codex_event(
            156,
            {
                "type": "tool-call",
                "name": "CodexPermission",
                "message": "允许我搜索历史 Codex 会话吗？",
            },
        )
        ready = {
            "seq": 157,
            "content": {
                "role": "agent",
                "content": {"type": "event", "data": {"type": "ready"}},
            },
        }
        self.assertFalse(CodexBridgeRuntime._has_ready_after_reply([permission, ready]))

    def test_final_qq_reply_wins_after_internal_permission_events(self):
        permission = codex_event(
            156,
            {
                "type": "tool-call",
                "name": "CodexPermission",
                "message": "允许我读取旧会话吗？",
            },
        )
        final = codex_event(
            160,
            {"type": "message", "message": "[[QQ_REPLY]]已切换到仙渊旧剧情项目。[[/QQ_REPLY]]"},
        )
        self.assertEqual(
            CodexBridgeRuntime._best_agent_text([permission, final]),
            "[[QQ_REPLY]]已切换到仙渊旧剧情项目。[[/QQ_REPLY]]",
        )


class AdminControllerPromptTests(unittest.TestCase):
    def test_controller_has_background_operation_playbook(self):
        source = MAIN.read_text(encoding="utf-8")
        self.assertIn("已由唯一管理员授权，是主控的后台操作", source)
        self.assertIn("不得逐项询问‘允许我……吗’", source)
        self.assertIn("desktop_codex_list_threads", source)
        self.assertIn("只有管理员明确说‘新对话’或‘新任务’", source)
        self.assertIn("不需要 HAPI 上线", source)
        self.assertIn("主动询问管理员并等待回答", source)


if __name__ == "__main__":
    unittest.main()
