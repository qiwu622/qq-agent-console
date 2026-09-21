from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugin" / "astrbot_plugin_codex_qq_bridge"


def load_wake_events_module():
    name = "astrbot_plugin_codex_qq_bridge.wake_events"
    package = types.ModuleType("astrbot_plugin_codex_qq_bridge")
    package.__path__ = [str(ROOT)]
    sys.modules.setdefault("astrbot_plugin_codex_qq_bridge", package)
    spec = importlib.util.spec_from_file_location(name, ROOT / "wake_events.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


class WakeEventTests(unittest.TestCase):
    def test_trusted_wake_flag_allows_bot_sender(self):
        module = load_wake_events_module()
        event = types.SimpleNamespace(
            is_wake=True,
            message_str="[系统唤醒] 备注: 提醒我：测试",
        )
        self.assertTrue(module.is_system_wake_event(event))
        self.assertTrue(module.should_accept_sender("3492290133", "3492290133", event))

    def test_normal_bot_message_is_still_rejected(self):
        module = load_wake_events_module()
        event = types.SimpleNamespace(is_wake=True, message_str="普通群消息")
        self.assertFalse(module.is_system_wake_event(event))
        self.assertFalse(module.should_accept_sender("3492290133", "3492290133", event))

    def test_missing_sender_is_always_rejected(self):
        module = load_wake_events_module()
        event = types.SimpleNamespace(is_wake=True)
        self.assertFalse(module.should_accept_sender("", "3492290133", event))

    def test_group_wake_does_not_require_at(self):
        module = load_wake_events_module()
        trusted = types.SimpleNamespace(
            is_wake=True,
            message_str="[系统唤醒] 备注: 提醒我：测试",
        )
        ordinary = types.SimpleNamespace(is_wake=True, message_str="普通群消息")
        self.assertTrue(module.should_process_group_event(False, trusted))
        self.assertFalse(module.should_process_group_event(False, ordinary))

    def test_reminder_wake_gets_immediate_message(self):
        module = load_wake_events_module()
        self.assertEqual(
            module.direct_reminder_message(
                "[系统唤醒] 备注: 一分钟后提醒：测试修复成功。"
            ),
            "提醒你：测试修复成功。",
        )

    def test_non_reminder_wake_still_goes_to_codex(self):
        module = load_wake_events_module()
        self.assertIsNone(
            module.direct_reminder_message("[系统唤醒] 备注: 检查天气后发送结果")
        )
        self.assertIsNone(module.direct_reminder_message("提醒我测试"))

    def test_plain_language_reminder_from_production(self):
        module = load_wake_events_module()
        self.assertEqual(module.direct_reminder_message(
            "[系统唤醒] 备注: 今天7点20提醒用户去拿打印的实习表并买一只笔"
        ), "提醒你：去拿打印的实习表并买一只笔")
        self.assertEqual(module.direct_reminder_message(
            "[系统唤醒] 备注: 提醒我喝水"
        ), "提醒你：喝水")
        self.assertIsNone(module.direct_reminder_message(
            "[系统唤醒] 备注: 检查天气后提醒我带伞"
        ))


if __name__ == "__main__":
    unittest.main()
