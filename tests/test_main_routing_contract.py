from __future__ import annotations

import ast
import unittest
from pathlib import Path


MAIN = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
    / "engine.py"
)


class MainRoutingContractTests(unittest.TestCase):
    @staticmethod
    def _load_static_method(name: str):
        tree = ast.parse(MAIN.read_text(encoding="utf-8"))
        plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "QQConversationEngine")
        method = next(node for node in plugin.body if isinstance(node, ast.FunctionDef) and node.name == name)
        module = ast.Module(
            body=[ast.Import(names=[ast.alias(name="re")]), ast.ClassDef(
                name="Probe",
                bases=[],
                keywords=[],
                body=[method],
                decorator_list=[],
            )],
            type_ignores=[],
        )
        ast.fix_missing_locations(module)
        namespace = {}
        exec(compile(module, str(MAIN), "exec"), namespace)
        return getattr(namespace["Probe"], name)

    def test_main_has_no_removed_group_gate_reference(self):
        tree = ast.parse(MAIN.read_text(encoding="utf-8"))
        loaded_names = {
            node.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        }
        self.assertNotIn("should_process_group_event", loaded_names)
        self.assertIn("should_dispatch", loaded_names)
        self.assertIn("should_block_unmentioned_group", loaded_names)

    def test_admin_private_chat_is_a_direct_codex_controller(self):
        source = MAIN.read_text(encoding="utf-8")
        self.assertNotIn(
            "handled = await self._handle_admin_natural_action(event, chat, clean_text)",
            source,
        )
        self.assertNotIn("已收到，任务", source)
        self.assertIn("desktop_codex_list_threads", source)
        self.assertIn("desktop_codex_search_projects", source)
        self.assertIn("desktop_codex_send_message", source)
        self.assertIn("desktop_codex_create_thread", source)
        self.assertIn("desktop_codex_archive_thread", source)
        self.assertIn("打开、查询、切换和发送电脑", source)
        self.assertIn("不需要 HAPI 上线", source)
        self.assertIn("绝不能为了这些操作创建 /mnt 空会话", source)
        self.assertIn("server-admin", source)
        self.assertNotIn("创建电脑会话只能选择 pc-admin 和白名单目录", source)
        self.assertIn("不得绕过审批", source)
        self.assertIn("_monitor_desktop_thread", source)
        self.assertIn("list_pending_approvals", source)
        self.assertIn("respond_approval", source)
        self.assertIn("Codex请求高风险操作", source)
        self.assertIn("审批请求会由后台桥接主动发送到当前管理员私聊", source)

    def test_pc_admin_service_covers_windows_mounts_without_exposing_linux_homes(self):
        unit = (
            MAIN.parents[2]
            / "deploy"
            / "qq-pc-worker"
            / "hapi-runner-pc-admin.service"
        ).read_text(encoding="utf-8")
        self.assertIn("--workspace-root /mnt", unit)
        self.assertIn("ReadWritePaths=/mnt ", unit)
        self.assertIn("InaccessiblePaths=-/root -/home/qqcodex", unit)
        self.assertNotIn("-/mnt/c", unit)
        self.assertNotIn("TemporaryFileSystem=/mnt", unit)

    def test_desktop_approval_words_map_to_supported_protocol_decisions(self):
        decide = self._load_static_method("_desktop_approval_decision")
        self.assertEqual(
            decide("本次会话允许", ["accept", "acceptForSession", "decline"]),
            "acceptForSession",
        )
        self.assertEqual(decide("本次会话允许", ["accept", "decline"]), "accept")
        self.assertEqual(decide("不允许", ["accept", "decline"]), "decline")

    def test_monitor_can_find_its_turn_after_a_newer_turn_becomes_current(self):
        select = self._load_static_method("_desktop_turn_from_snapshot")
        snapshot = {
            "turn_id": "turn-new",
            "turn_status": "inProgress",
            "active": True,
            "recent_turns": [
                {"id": "turn-target", "status": "completed", "final_response": "done"},
                {"id": "turn-new", "status": "inProgress"},
            ],
        }
        selected = select(snapshot, "turn-target")
        self.assertEqual(selected["status"], "completed")
        self.assertEqual(selected["final_response"], "done")

    def test_monitor_never_treats_unverified_historical_interruption_as_current(self):
        select = self._load_static_method("_desktop_turn_from_snapshot")
        selected = select({
            "status_known": False, "turn_id": "newer", "turn_status": "unknown",
            "recent_turns": [{"id": "target", "status": "interrupted"}],
        }, "target")
        self.assertEqual(selected["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
