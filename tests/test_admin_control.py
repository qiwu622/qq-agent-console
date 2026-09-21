import importlib.util
import json
import sys
import unittest
from pathlib import Path


MODULE_PATH = (
    Path(__file__).parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
    / "admin_control.py"
)
SPEC = importlib.util.spec_from_file_location("admin_control", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def projects():
    return MODULE.parse_admin_projects(
        json.dumps(
            [
                {
                    "id": "qq-codex-deploy",
                    "name": "QQ机器人桥接",
                    "path": "/mnt/d/work/qq-codex-deploy",
                    "aliases": ["机器人", "bridge"],
                },
                {
                    "id": "website",
                    "name": "网站",
                    "path": "/mnt/d/work/site",
                },
            ],
            ensure_ascii=False,
        )
    )


class AdminControlTests(unittest.TestCase):
    def test_parse_and_match_projects(self):
        values = projects()
        self.assertEqual(values[0].machine, "pc-admin")
        self.assertEqual(MODULE.find_project(values, "机器人").id, "qq-codex-deploy")
        self.assertEqual(MODULE.find_project(values, "打开网站项目").id, "website")

    def test_admin_actions_are_short_natural_phrases(self):
        self.assertEqual(MODULE.parse_admin_action("换项目"), ("projects", ""))
        self.assertEqual(MODULE.parse_admin_action("3"), ("number", "3"))
        self.assertEqual(
            MODULE.parse_admin_action("打开 QQ机器人桥接 项目"),
            ("select_project", "QQ机器人桥接"),
        )
        self.assertEqual(MODULE.parse_admin_action("帮我修复测试"), ("message", "帮我修复测试"))

    def test_menu_marks_current_project(self):
        menu = MODULE.format_project_menu(projects(), "website")
        self.assertIn("1. QQ机器人桥接", menu)
        self.assertIn("2. 网站（当前）", menu)

    def test_error_sanitiser_hides_credentials(self):
        value = MODULE.sanitise_error(
            'HTTP 401 Authorization: Bearer abcdef012345 '
            'token=secretvalue12345 {"access_token": "jsonsecret12345"}'
        )
        self.assertNotIn("abcdef012345", value)
        self.assertNotIn("secretvalue12345", value)
        self.assertNotIn("jsonsecret12345", value)
        self.assertIn("[已隐藏]", value)

    def test_rejects_root_or_parent_traversal_project_paths(self):
        for path in ("/", "/mnt/d/project/../private"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                MODULE.parse_admin_projects([{"id": "bad", "path": path}])


if __name__ == "__main__":
    unittest.main()
