from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugin" / "astrbot_plugin_codex_qq_bridge"


def load_routing_module():
    name = "astrbot_plugin_codex_qq_bridge.event_routing"
    package = types.ModuleType("astrbot_plugin_codex_qq_bridge")
    package.__path__ = [str(ROOT)]
    sys.modules.setdefault("astrbot_plugin_codex_qq_bridge", package)
    spec = importlib.util.spec_from_file_location(name, ROOT / "event_routing.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def fake_event(*, direct_group_id="", object_group_id="", umo="", is_wake=False, message_str=""):
    message_obj = types.SimpleNamespace(group_id=object_group_id)
    return types.SimpleNamespace(
        get_group_id=lambda: direct_group_id,
        message_obj=message_obj,
        unified_msg_origin=umo,
        is_wake=is_wake,
        message_str=message_str,
    )


class EventRoutingTests(unittest.TestCase):
    def test_uses_message_object_group_id_when_adapter_method_is_empty(self):
        module = load_routing_module()
        event = fake_event(object_group_id="905930552")
        self.assertEqual(module.resolve_group_id(event), "905930552")

    def test_uses_group_origin_when_both_group_id_fields_are_empty(self):
        module = load_routing_module()
        event = fake_event(umo="小鸟游六花1:GroupMessage:905930552")
        self.assertEqual(module.resolve_group_id(event), "905930552")

    def test_unmentioned_group_content_never_dispatches(self):
        module = load_routing_module()
        event = fake_event(umo="小鸟游六花1:GroupMessage:905930552")
        self.assertFalse(module.should_dispatch("group", mentioned=False, event=event))

    def test_mentioned_group_content_dispatches(self):
        module = load_routing_module()
        event = fake_event(umo="小鸟游六花1:GroupMessage:905930552")
        self.assertTrue(module.should_dispatch("group", mentioned=True, event=event))

    def test_trusted_wake_is_the_only_unmentioned_group_exception(self):
        module = load_routing_module()
        ordinary = fake_event(
            umo="小鸟游六花1:GroupMessage:905930552",
            is_wake=True,
            message_str="普通群消息",
        )
        trusted = fake_event(
            umo="小鸟游六花1:GroupMessage:905930552",
            is_wake=True,
            message_str="[系统唤醒] 备注: 提醒我：喝水",
        )
        self.assertFalse(module.should_dispatch("group", mentioned=False, event=ordinary))
        self.assertTrue(module.should_dispatch("group", mentioned=False, event=trusted))

    def test_plain_group_content_is_blocked_but_plugin_commands_are_preserved(self):
        module = load_routing_module()
        event = fake_event(
            umo="小鸟游六花1:GroupMessage:905930552",
            is_wake=True,
            message_str="[图片]",
        )
        self.assertTrue(module.should_block_unmentioned_group("group", False, event, "[图片]"))
        self.assertFalse(module.should_block_unmentioned_group("group", False, event, "/未来任务"))


if __name__ == "__main__":
    unittest.main()
