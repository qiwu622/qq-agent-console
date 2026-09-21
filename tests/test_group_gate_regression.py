from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugin" / "astrbot_plugin_codex_qq_bridge"
PACKAGE = "astrbot_plugin_codex_qq_bridge"


def load_module(name: str, filename: str):
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT)]
    sys.modules.setdefault(PACKAGE, package)
    spec = importlib.util.spec_from_file_location(f"{PACKAGE}.{name}", ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{PACKAGE}.{name}"] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


class GroupGateRegressionTests(unittest.TestCase):
    def test_astrbot_wake_flag_alone_does_not_dispatch_plain_group_content(self):
        routing = load_module("event_routing", "event_routing.py")
        event = types.SimpleNamespace(is_wake=True, message_str="plain group content")
        self.assertFalse(routing.should_dispatch("group", mentioned=False, event=event))

    def test_system_wake_marker_remains_an_unmentioned_exception(self):
        routing = load_module("event_routing", "event_routing.py")
        event = types.SimpleNamespace(
            is_wake=True,
            message_str="[系统唤醒] 备注: 提醒我：测试",
        )
        self.assertTrue(routing.should_dispatch("group", mentioned=False, event=event))

    def test_plain_images_are_blocked_but_slash_commands_are_preserved(self):
        routing = load_module("event_routing", "event_routing.py")
        event = types.SimpleNamespace(is_wake=True, message_str="[image]")
        self.assertTrue(
            routing.should_block_unmentioned_group("group", False, event, "[image]")
        )
        self.assertFalse(
            routing.should_block_unmentioned_group("group", False, event, "/future")
        )


if __name__ == "__main__":
    unittest.main()
