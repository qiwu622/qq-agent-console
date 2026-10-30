from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SolMaxDefaultsContractTests(unittest.TestCase):
    def test_bridge_schema_defaults_to_sol_max(self):
        schema = json.loads(
            (ROOT / "plugin" / "astrbot_plugin_codex_qq_bridge" / "_conf_schema.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(schema["model"]["default"], "gpt-5.6-sol")
        self.assertEqual(schema["reasoning_effort"]["default"], "max")

    def test_installer_writes_sol_max(self):
        source = (ROOT / "install_plugin.py").read_text(encoding="utf-8")
        self.assertIn('"model": "gpt-5.6-sol"', source)
        self.assertIn('"reasoning_effort": "max"', source)

    def test_hapi_codex_creation_defaults_are_explicit(self):
        source = (
            ROOT / "reference" / "astrbot_plugin_hapi_connector" / "llm_integration.py"
        ).read_text(encoding="utf-8")
        self.assertIn('normalized_effort = "max"', source)
        self.assertIn('normalized_model = normalized_model or "gpt-5.6-sol"', source)
        self.assertIn('approval_payload["model_reasoning_effort"] = normalized_effort', source)
        self.assertIn('approval_payload["model"] = normalized_model', source)

    def test_desktop_task_and_server_session_safety_text_is_preserved(self):
        source = (
            ROOT / "plugin" / "astrbot_plugin_codex_qq_bridge" / "engine.py"
        ).read_text(encoding="utf-8")
        self.assertIn("工具返回的可用模型", source)
        self.assertIn("保留当前设置", source)
        self.assertIn("新桌面任务和服务器会话都不得绕过审批", source)
        self.assertIn("desktop_codex_create_thread", source)


if __name__ == "__main__":
    unittest.main()
