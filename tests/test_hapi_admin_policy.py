from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

MODULE_PATH = (Path(__file__).resolve().parents[1] / "reference"
               / "astrbot_plugin_hapi_connector" / "admin_policy.py")
spec = importlib.util.spec_from_file_location("hapi_admin_policy_under_test", MODULE_PATH)
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = module
spec.loader.exec_module(module)


class HapiAdminPolicyTests(unittest.TestCase):
    def test_pc_admin_accepts_all_windows_mounts(self):
        for path in (
            "/mnt",
            "/mnt/c/Users/example/old-project",
            "/mnt/d/友情/Desktop/gpt/another-project",
            "/mnt/e/ops",
            "/mnt/f/archive/project",
        ):
            with self.subTest(path=path):
                self.assertEqual(module.normalise_pc_admin_directory(path), (True, path))

    def test_pc_admin_rejects_linux_and_traversal_paths(self):
        for path in ("/", "/root", "/etc", "/mnt/../etc", "mnt/d/project", ""):
            with self.subTest(path=path):
                ok, _ = module.normalise_pc_admin_directory(path)
                self.assertFalse(ok)

    def test_max_and_ultra_model_policy(self):
        self.assertIsNone(module.validate_codex_model_effort("gpt-5.6-sol", "max"))
        self.assertIsNone(module.validate_codex_model_effort("gpt-5.6-sol", "ultra"))
        self.assertIsNone(module.validate_codex_model_effort("gpt-5.6-terra", "ultra"))
        self.assertIsNotNone(module.validate_codex_model_effort("gpt-5.6-luna", "ultra"))

    def test_unknown_model_remains_blocked(self):
        self.assertIsNotNone(module.validate_codex_model_effort("unexpected-model", "max"))

    def test_admin_host_aliases_resolve_to_online_uuid_machines(self):
        machines = [
            {"id": "uuid-server", "hostname": "server-host", "metadata": {"host": "server-admin"}},
            {"id": "uuid-pc", "hostname": "desktop-host", "metadata": {"host": "pc-admin"}},
        ]
        self.assertEqual(module.resolve_admin_machine(machines, "pc-admin")["id"], "uuid-pc")
        self.assertEqual(module.resolve_admin_machine(machines, "server-admin")["id"], "uuid-server")
        self.assertEqual(module.resolve_admin_machine(machines, "uuid-pc")["id"], "uuid-pc")

    def test_public_alias_is_never_promoted_to_admin(self):
        machines = [
            {"id": "uuid-public", "hostname": "public-host", "metadata": {"host": "qq-pc"}},
        ]
        self.assertIsNone(module.resolve_admin_machine(machines, "qq-pc"))

    def test_ambiguous_admin_alias_is_rejected(self):
        machines = [
            {"id": "first", "metadata": {"host": "pc-admin"}},
            {"id": "second", "metadata": {"host": "pc-admin"}},
        ]
        self.assertIsNone(module.resolve_admin_machine(machines, "pc-admin"))

    def test_admin_machine_host_uses_guarded_names_only(self):
        self.assertEqual(module.admin_machine_host({"metadata": {"host": "pc-admin"}}), "pc-admin")
        self.assertEqual(module.admin_machine_host({"hostname": "server-admin"}), "server-admin")
        self.assertEqual(module.admin_machine_host({"metadata": {"host": "qq-pc"}}), "")


if __name__ == "__main__":
    unittest.main()
