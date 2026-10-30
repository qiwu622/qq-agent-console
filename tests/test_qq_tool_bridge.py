from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
)


class FakeMessage:
    def __init__(self, role, content):
        self.role = role
        self.content = content


class FakeImageURLPart:
    def __init__(self, url):
        self.image_url = types.SimpleNamespace(url=url)


class FakeAstrAgentContext:
    def __init__(self, context, event):
        self.context = context
        self.event = event


class FakeAgentContextWrapper:
    def __init__(self, context, messages, tool_call_timeout):
        self.context = context
        self.messages = messages
        self.tool_call_timeout = tool_call_timeout


class FakeExecutor:
    calls = []

    @classmethod
    async def execute(cls, tool, run_context, **arguments):
        cls.calls.append((tool.name, arguments))
        if tool.name == "view_qq_avatar":
            run_context.messages[0].content.append(
                FakeImageURLPart("https://example.test/avatar.png")
            )
        content = types.SimpleNamespace(type="text", text=f"called {tool.name}")
        yield types.SimpleNamespace(content=[content])


agent_message = types.ModuleType("astrbot.core.agent.message")
agent_message.ImageURLPart = FakeImageURLPart
agent_message.Message = FakeMessage
agent_context = types.ModuleType("astrbot.core.astr_agent_context")
agent_context.AgentContextWrapper = FakeAgentContextWrapper
agent_context.AstrAgentContext = FakeAstrAgentContext
agent_exec = types.ModuleType("astrbot.core.astr_agent_tool_exec")
agent_exec.FunctionToolExecutor = FakeExecutor
sys.modules["astrbot.core.agent.message"] = agent_message
sys.modules["astrbot.core.astr_agent_context"] = agent_context
sys.modules["astrbot.core.astr_agent_tool_exec"] = agent_exec

sys.path.insert(0, str(ROOT.parents[1]))

spec = importlib.util.spec_from_file_location(
    "plugin.astrbot_plugin_codex_qq_bridge.qq_tool_bridge",
    ROOT / "qq_tool_bridge.py",
)
module = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(module)
AstrBotQQToolBridge = module.AstrBotQQToolBridge


class FakeTool:
    def __init__(self, name, module_name, *, active=True, parameters=None):
        self.name = name
        self.description = f"description for {name}"
        self.parameters = parameters or {"type": "object", "properties": {}}
        self.active = active
        self.handler_module_path = module_name
        self.handler = None


class FakeContext:
    def __init__(self, tools):
        self.manager = types.SimpleNamespace(func_list=tools)

    def get_llm_tool_manager(self):
        return self.manager


class FakeDesktopTools:
    def __init__(self):
        self.calls = []

    def list_tools(self):
        return [
            {
                "name": "desktop_codex_list_threads",
                "description": "desktop threads",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "desktop_take_screenshot",
                "description": "desktop screenshot",
                "parameters": {"type": "object", "properties": {}},
            },
        ]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "desktop_take_screenshot":
            return {
                "name": name,
                "text": "captured",
                "image_urls": [],
                "_image_bytes": b"\xff\xd8\xffsafe-jpeg",
            }
        return {"name": name, "text": "desktop called", "image_urls": []}


class FakeFavoriteEmojiService:
    def __init__(self):
        self.calls = []

    def list_tools(self, umo):
        if umo != "qq:group:1":
            return []
        return [
            {
                "name": "qq_save_favorite_emoji",
                "description": "save favorite emoji",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
            }
        ]

    async def call_tool(self, umo, name, arguments):
        self.calls.append((umo, name, arguments))
        return {"name": name, "text": "favorite saved", "image_urls": []}


class QQToolBridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeExecutor.calls.clear()
        self.event = types.SimpleNamespace(
            unified_msg_origin="qq:group:1",
            get_sender_id=lambda: "3498083910",
            get_group_id=lambda: "1",
        )
        self.tools = [
            FakeTool(
                "schedule",
                "data.plugins.astrbot_plugin_qq_tools.tools.wake_schedule",
                parameters={
                    "type": "object",
                    "properties": {"time": {"type": "integer"}},
                    "required": ["time"],
                },
            ),
            FakeTool(
                "view_qq_avatar",
                "data.plugins.astrbot_plugin_qq_tools.tools.view_avatar",
            ),
            FakeTool(
                "disabled",
                "data.plugins.astrbot_plugin_qq_tools.tools.disabled",
                active=False,
            ),
            FakeTool("unrelated", "data.plugins.some_other_plugin.tools"),
            FakeTool(
                "hapi_coding_list_sessions",
                "data.plugins.astrbot_plugin_hapi_connector.main",
            ),
        ]
        self.bridge = AstrBotQQToolBridge(
            FakeContext(self.tools),
            lambda umo: self.event if umo == self.event.unified_msg_origin else None,
            admin_qq="3498083910",
            desktop_tools=FakeDesktopTools(),
        )

    async def test_lists_only_active_qq_tools(self):
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertEqual([tool["name"] for tool in tools], ["schedule", "view_qq_avatar"])

    async def test_executes_with_current_scoped_event(self):
        result = await self.bridge.call_tool(
            self.event.unified_msg_origin,
            "schedule",
            {"time": 180},
        )
        self.assertEqual(result["text"], "called schedule")
        self.assertEqual(FakeExecutor.calls, [("schedule", {"time": 180})])

    async def test_hapi_tools_are_visible_only_in_unique_admin_private_chat(self):
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertNotIn("hapi_coding_list_sessions", [tool["name"] for tool in tools])

        self.event.get_group_id = lambda: ""
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertIn("hapi_coding_list_sessions", [tool["name"] for tool in tools])

        self.event.get_sender_id = lambda: "other-user"
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertNotIn("hapi_coding_list_sessions", [tool["name"] for tool in tools])

    async def test_desktop_tools_are_visible_and_callable_only_in_admin_private_chat(self):
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertNotIn("desktop_codex_list_threads", [tool["name"] for tool in tools])
        with self.assertRaises(KeyError):
            await self.bridge.call_tool(
                self.event.unified_msg_origin,
                "desktop_codex_list_threads",
                {},
            )

        self.event.get_group_id = lambda: ""
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertIn("desktop_codex_list_threads", [tool["name"] for tool in tools])
        result = await self.bridge.call_tool(
            self.event.unified_msg_origin,
            "desktop_codex_list_threads",
            {},
        )
        self.assertEqual(result["text"], "desktop called")

        self.event.get_sender_id = lambda: "other-user"
        tools = await self.bridge.list_tools(self.event.unified_msg_origin)
        self.assertNotIn("desktop_codex_list_threads", [tool["name"] for tool in tools])

    async def test_screenshot_is_sent_only_to_the_current_admin_private_event(self):
        self.event.get_group_id = lambda: ""
        sender = mock.AsyncMock()
        with mock.patch.object(
            self.bridge,
            "_send_desktop_screenshot",
            new=sender,
        ):
            result = await self.bridge.call_tool(
                self.event.unified_msg_origin,
                "desktop_take_screenshot",
                {},
            )
        sender.assert_awaited_once_with(self.event, b"\xff\xd8\xffsafe-jpeg")
        self.assertNotIn("_image_bytes", result)
        self.assertIn("sent", result["text"])

        self.event.get_group_id = lambda: "1"
        with self.assertRaises(KeyError):
            await self.bridge.call_tool(
                self.event.unified_msg_origin,
                "desktop_take_screenshot",
                {},
            )

    async def test_returns_images_injected_by_tool(self):
        result = await self.bridge.call_tool(
            self.event.unified_msg_origin,
            "view_qq_avatar",
            {},
        )
        self.assertEqual(result["image_urls"], ["https://example.test/avatar.png"])

    async def test_rejects_invalid_arguments_and_inactive_turn(self):
        with self.assertRaises(ValueError):
            await self.bridge.call_tool(
                self.event.unified_msg_origin,
                "schedule",
                {"time": "later"},
            )
        with self.assertRaises(RuntimeError):
            await self.bridge.call_tool("qq:group:2", "schedule", {"time": 60})

    async def test_lists_validates_and_calls_scoped_favorite_emoji_tool(self):
        favorite = FakeFavoriteEmojiService()
        bridge = AstrBotQQToolBridge(
            FakeContext(self.tools),
            lambda umo: self.event if umo == self.event.unified_msg_origin else None,
            favorite_emoji_service=favorite,
        )
        tools = await bridge.list_tools(self.event.unified_msg_origin)
        self.assertIn("qq_save_favorite_emoji", [tool["name"] for tool in tools])
        with self.assertRaises(ValueError):
            await bridge.call_tool(
                self.event.unified_msg_origin,
                "qq_save_favorite_emoji",
                {},
            )
        result = await bridge.call_tool(
            self.event.unified_msg_origin,
            "qq_save_favorite_emoji",
            {"path": "/workspace/sticker.png"},
        )
        self.assertEqual(result["text"], "favorite saved")
        self.assertEqual(
            favorite.calls,
            [
                (
                    self.event.unified_msg_origin,
                    "qq_save_favorite_emoji",
                    {"path": "/workspace/sticker.png"},
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
