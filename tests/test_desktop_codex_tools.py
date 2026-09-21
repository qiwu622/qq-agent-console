from __future__ import annotations

import base64
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "plugin" / "astrbot_plugin_codex_qq_bridge" / "desktop_codex_tools.py"
SPEC = importlib.util.spec_from_file_location("desktop_codex_tools", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


class DesktopCodexToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tools = MODULE.DesktopCodexTools(
            "http://172.21.0.1:36200",
            "x" * 48,
        )

    def test_tools_expose_fixed_actions_without_shell_or_delete(self):
        names = {item["name"] for item in self.tools.list_tools()}
        self.assertEqual(
            names,
            {
                "desktop_codex_archive_thread",
                "desktop_codex_create_thread",
                "desktop_codex_list_threads",
                "desktop_codex_open_thread",
                "desktop_codex_search_projects",
                "desktop_codex_send_message",
                "desktop_codex_watch_thread",
                "desktop_take_screenshot",
            },
        )
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("delete_thread", source)

    async def test_list_maps_project_path_to_bridge_cwd(self):
        with mock.patch.object(
            self.tools,
            "_request",
            return_value={"threads": [], "count": 0},
        ) as request:
            result = await self.tools.call_tool(
                "desktop_codex_list_threads",
                {"project_path": r"D:\Downloads\xiany-main", "limit": 5},
            )
        payload = request.call_args.args[0]
        self.assertEqual(payload["action"], "list_threads")
        self.assertEqual(payload["cwd"], r"D:\Downloads\xiany-main")
        self.assertNotIn("project_path", payload)
        self.assertEqual(json.loads(result["text"])["count"], 0)

    async def test_create_requires_explicit_project_path(self):
        with self.assertRaisesRegex(ValueError, "project_path"):
            await self.tools.call_tool("desktop_codex_create_thread", {"message": "hello"})

    async def test_desktop_turns_default_to_sol_max(self):
        with mock.patch.object(self.tools, "_request", return_value={}) as request:
            await self.tools.call_tool(
                "desktop_codex_create_thread",
                {"project_path": r"D:\Projects\app"},
            )
        payload = request.call_args.args[0]
        self.assertEqual(payload["model"], "gpt-5.6-sol")
        self.assertEqual(payload["reasoning_effort"], "max")

    async def test_existing_desktop_send_preserves_model_unless_explicitly_overridden(self):
        with mock.patch.object(self.tools, "_request", return_value={}) as request:
            await self.tools.call_tool("desktop_codex_send_message", {
                "thread_id": "01a00976-cad5-7e00-a600-45815db2b786", "message": "继续",
            })
        payload = request.call_args.args[0]
        self.assertNotIn("model", payload)
        self.assertNotIn("reasoning_effort", payload)

    async def test_screenshot_is_validated_and_returned_as_private_bytes(self):
        raw = b"\xff\xd8\xffsafe-jpeg"
        with mock.patch.object(
            self.tools,
            "_request",
            return_value={
                "captured": True,
                "mime_type": "image/jpeg",
                "dimensions": "1920x1080",
                "size": len(raw),
                "captured_at": 123,
                "image_base64": base64.b64encode(raw).decode("ascii"),
            },
        ) as request:
            result = await self.tools.call_tool("desktop_take_screenshot", {})
        self.assertEqual(request.call_args.args[0], {"action": "capture_screenshot"})
        self.assertEqual(result["_image_bytes"], raw)
        self.assertNotIn("image_base64", result["text"])
        self.assertIn("1920x1080", result["text"])

    async def test_screenshot_rejects_invalid_image_data(self):
        with mock.patch.object(
            self.tools,
            "_request",
            return_value={"captured": True, "image_base64": "bm90LWEtanBlZw=="},
        ):
            with self.assertRaisesRegex(RuntimeError, "non-JPEG"):
                await self.tools.call_tool("desktop_take_screenshot", {})

    async def test_unknown_tool_is_rejected_without_http_request(self):
        with mock.patch.object(self.tools, "_request") as request:
            with self.assertRaises(KeyError):
                await self.tools.call_tool("desktop_codex_shell", {"command": "whoami"})
        request.assert_not_called()

    async def test_internal_approval_helpers_are_not_exposed_as_model_tools(self):
        with mock.patch.object(
            self.tools,
            "_request",
            side_effect=[
                {"approvals": [{"approval_id": "approval-safe"}]},
                {"resolved": True, "decision": "accept"},
                {"status": {"type": "active"}},
            ],
        ) as request:
            pending = await self.tools.list_pending_approvals("thread-safe")
            resolved = await self.tools.respond_approval("approval-safe", "accept")
            status = await self.tools.thread_status("thread-safe")
        self.assertEqual(pending[0]["approval_id"], "approval-safe")
        self.assertTrue(resolved["resolved"])
        self.assertEqual(status["type"], "active")
        self.assertEqual(
            [call.args[0]["action"] for call in request.call_args_list],
            ["list_approvals", "respond_approval", "thread_status"],
        )
        self.assertNotIn("desktop_codex_respond_approval", {item["name"] for item in self.tools.list_tools()})

    async def test_watch_reads_status_without_exposing_approval_resolution(self):
        with mock.patch.object(
            self.tools,
            "_request",
            return_value={
                "active": True,
                "phase": "running",
                "turn_id": "turn-active",
                "thread": {"id": "thread-safe"},
            },
        ) as request:
            result = await self.tools.call_tool(
                "desktop_codex_watch_thread",
                {"thread_id": "01a00976-cad5-7e00-a600-45815db2b786"},
            )
        self.assertEqual(request.call_args.args[0]["action"], "thread_status")
        self.assertTrue(json.loads(result["text"])["active"])

    def test_short_token_disables_all_tools(self):
        tools = MODULE.DesktopCodexTools("http://127.0.0.1:36200", "short")
        self.assertFalse(tools.enabled)
        self.assertEqual(tools.list_tools(), [])


if __name__ == "__main__":
    unittest.main()
