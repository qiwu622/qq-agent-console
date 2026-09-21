from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
    / "store.py"
)
SPEC = importlib.util.spec_from_file_location("admin_store", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
BridgeStore = MODULE.BridgeStore


class AdminStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = BridgeStore(str(Path(self.tmp.name) / "bridge.db"))
        self.umo = "qq:private:admin"
        self.store.ensure_chat(self.umo, "private", "admin")

    def tearDown(self):
        self.tmp.cleanup()

    def test_project_binding_task_session_and_recent_restore(self):
        first = self.store.create_admin_task(self.umo, "one", "first", "pc-admin")
        self.store.update_admin_task(first["id"], session_id="session-one", status="running")
        second = self.store.create_admin_task(self.umo, "two", "second", "pc-admin")
        self.store.update_admin_task(second["id"], session_id="session-two")

        restored = self.store.select_admin_project(self.umo, "one")
        self.assertEqual(restored["id"], first["id"])
        self.assertEqual(restored["session_id"], "session-one")
        self.assertEqual(self.store.current_admin_task(self.umo)["id"], first["id"])

    def test_newest_task_is_restored_and_chat_scopes_cannot_cross(self):
        old = self.store.create_admin_task(self.umo, "one", "old", "pc-admin")
        newest = self.store.create_admin_task(self.umo, "one", "newest", "pc-admin")
        self.assertEqual(self.store.select_admin_project(self.umo, "one")["id"], newest["id"])

        other = "qq:private:other"
        self.store.ensure_chat(other, "private", "other")
        self.assertIsNone(self.store.get_admin_task(old["id"], other))

    def test_pc_admin_never_uses_public_chat_session_column(self):
        with self.assertRaises(ValueError):
            self.store.set_session(self.umo, "pc_admin", "must-not-be-public")
        self.assertIsNone(self.store.get_chat(self.umo)["public_session_id"])


if __name__ == "__main__":
    unittest.main()
