from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "deploy" / "qq-pc-worker" / "desktop_codex_bridge.py"
SPEC = importlib.util.spec_from_file_location("desktop_codex_bridge", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


THREAD_ID = "01a00976-cad5-7e00-a600-45815db2b786"


class FakeAppServer:
    def __init__(self, threads=None):
        self.threads = list(threads or [])
        self.requests = []
        self.restarted = False
        self.turn_states = {}
        self.fail_thread_read = False

    def request(self, method, params, timeout=25):
        self.requests.append((method, params, timeout))
        if method == "thread/list":
            return {"data": self.threads}
        if method == "thread/start":
            return {
                "thread": {
                    "id": THREAD_ID,
                    "cwd": params["cwd"],
                    "name": "",
                    "preview": "",
                }
            }
        if method == "thread/resume":
            return {"thread": {"id": params["threadId"]}}
        if method == "thread/read":
            if self.fail_thread_read:
                raise MODULE.CodexProtocolError("thread is not indexed yet")
            thread = next(
                (item for item in self.threads if item.get("id") == params["threadId"]),
                {"id": params["threadId"]},
            )
            return {"thread": {**thread, "turns": list(thread.get("turns") or [])}}
        if method == "turn/start":
            return {"turn": {"id": "turn-safe", "status": "inProgress"}}
        if method == "turn/steer":
            return {"turnId": params["expectedTurnId"]}
        if method == "thread/archive":
            return {}
        raise AssertionError(method)

    def restart(self):
        self.restarted = True

    def pending_approvals(self, thread_id=None):
        return [{"approval_id": "approval-safe", "thread_id": thread_id, "kind": "command"}]

    def resolve_approval(self, approval_id, decision):
        return {"resolved": True, "approval_id": approval_id, "decision": decision}

    def record_started_turn(self, thread_id, turn):
        self.turn_states[thread_id] = {
            "thread_id": thread_id,
            "turn_id": turn["id"],
            "status": turn.get("status", "inProgress"),
            "active": True,
            "revision": 1,
        }

    def turn_state(self, thread_id):
        return dict(self.turn_states.get(thread_id) or {})


def make_service(threads=None):
    service = MODULE.DesktopCodexService.__new__(MODULE.DesktopCodexService)
    service.codex_exe = r"C:\Program Files\OpenAI\codex.exe"
    service.app_server = FakeAppServer(threads)
    return service


class DesktopCodexBridgeTests(unittest.TestCase):
    def test_current_desktop_pipe_name_is_discovered_and_validated(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logs = Path(temp_dir) / "Codex/Logs/2026/10/23"
            logs.mkdir(parents=True)
            pipe = r"\\.\pipe\codex-app-tools-38409252-3fad-41d5-bb87-4973eafc3849"
            browser = r"\\.\pipe\codex-browser-use-486924d1-2a40-4f39-b2bb-7ae1e05af07d"
            (logs / "codex-desktop-fixture-t0-i1.log").write_text(
                f"dynamic_app_tools_listening pipePath={pipe}\n"
                f"browser-use native pipe listening pipePath={browser}\n", encoding="utf-8")
            with mock.patch.dict(MODULE.os.environ, {"LOCALAPPDATA": temp_dir, "CODEX_APP_TOOLS_PIPE_PATH": ""}):
                self.assertEqual(MODULE.desktop_pipe_candidates(), [pipe])
            self.assertIsNotNone(MODULE.APP_TOOLS_PIPE_RE.fullmatch(pipe))

    def test_current_inherited_app_pipe_is_supported(self):
        pipe = r"\\.\pipe\codex-app-tools-38409252-3fad-41d5-bb87-4973eafc3849"
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(MODULE.os.environ, {"LOCALAPPDATA": temp_dir, "CODEX_APP_TOOLS_PIPE_PATH": pipe}):
                self.assertEqual(MODULE.desktop_pipe_candidates(), [pipe])

    def test_native_transport_includes_current_app_caller_metadata(self):
        def current_app(_argv, **options):
            request = json.loads(options['input'])['request']
            params = request['params']
            if params.get('callerSource') != 'codex' or params.get('hostId') != 'local':
                reply = {'id': request['id'], 'error': {'message': 'Invalid app tool request'}}
            else:
                reply = {'id': request['id'], 'result': {'success': True, 'contentItems': [
                    {'type': 'inputText', 'text': json.dumps({'thread': {'id': THREAD_ID, 'status': {'type': 'active'}}})}]}}
            return mock.Mock(returncode=0, stdout=json.dumps(reply).encode(), stderr=b'')
        with mock.patch.object(MODULE, 'desktop_pipe_candidates', return_value=['pipe-fixture']), \
             mock.patch.object(MODULE.subprocess, 'run', side_effect=current_app):
            result = MODULE.CodexDesktopClient().call_tool('read_thread', {'threadId': THREAD_ID}, THREAD_ID)
        self.assertEqual(result['thread']['status']['type'], 'active')

    def test_scheduled_service_discovers_store_app_physical_log_not_browser_pipe(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logs = Path(temp_dir) / "Packages/OpenAI.Codex_test/LocalCache/Local/Codex/Logs/2026/09/16"
            logs.mkdir(parents=True)
            pipe = r"\\.\pipe\codex-browser-use-38409252-3fad-41d5-bb87-4973eafc3849"
            browser_pipe = r"\\.\pipe\codex-browser-use-486924d1-2a40-4f39-b2bb-7ae1e05af07d"
            (logs / "codex-desktop-fixture-t0-i1.log").write_text(
                f"dynamic_app_tools_listening pipePath={pipe}\n"
                f"browser-use native pipe listening pipePath={browser_pipe}\n", encoding="utf-8",
            )
            with mock.patch.dict(MODULE.os.environ, {"LOCALAPPDATA": temp_dir, "CODEX_APP_TOOLS_PIPE_PATH": ""}):
                self.assertEqual(MODULE.desktop_pipe_candidates(), [pipe])

    def test_background_pythonw_uses_hidden_console_helper_for_pipe_io(self):
        reply = {"result": {"success": True, "contentItems": [{"type": "inputText", "text": "{\"threads\":[]}"}]}}
        with (
            mock.patch.object(MODULE.sys, "executable", "C:/Python/pythonw.exe"),
            mock.patch.object(MODULE, "desktop_pipe_candidates", return_value=["pipe-fixture"]),
            mock.patch.object(MODULE.subprocess, "run", return_value=mock.Mock(
                returncode=0, stdout=json.dumps(reply).encode(), stderr=b"",
            )) as run,
        ):
            result = MODULE.CodexDesktopClient().call_tool("list_threads", {"limit": 5}, THREAD_ID)
        self.assertEqual(Path(run.call_args.args[0][0]).name, "python.exe")
        self.assertEqual(result, {"threads": []})
        self.assertEqual(run.call_args.kwargs["timeout"], 25)

    def test_desktop_owned_active_task_overrides_second_process_not_loaded(self):
        service = make_service([{
            "id": THREAD_ID, "name": "桌面任务", "cwd": r"D:\Projects\demo",
            "status": {"type": "notLoaded"},
            "turns": [{"id": "external-turn", "status": "interrupted", "items": []}],
        }])
        desktop = mock.Mock()
        desktop.call_tool.side_effect = lambda name, arguments, thread_id: {
            "list_threads": {"threads": [{"id": THREAD_ID, "kind": "codex", "hostId": "local",
                "title": "桌面任务", "cwd": r"D:\Projects\demo", "status": "active"}]},
            "read_thread": {"thread": {"id": THREAD_ID, "status": {"type": "active"}},
                "turns": [{"id": "external-turn", "status": "inProgress", "items": [
                    {"type": "agentMessage", "phase": "commentary", "text": "仍在运行"}]}]},
        }[name]
        service.desktop_client = desktop
        result = service.list_threads()
        self.assertTrue(result["threads"][0]["active"])
        self.assertEqual(result["running_count"], 1)
        status = service.thread_status(THREAD_ID)
        self.assertTrue(status["active"])
        self.assertEqual(status["phase"], "running")
        self.assertEqual(status["status_source"], "desktop_app")
        self.assertEqual(status["latest_commentary"], "仍在运行")

    def test_disconnected_desktop_is_unknown_not_a_false_stopped_task(self):
        service = make_service([{
            "id": THREAD_ID, "status": {"type": "notLoaded"},
            "turns": [{"id": "external-turn", "status": "interrupted", "items": []}],
        }])
        service.desktop_client = mock.Mock()
        service.desktop_client.call_tool.side_effect = MODULE.BridgeError("desktop closed")
        result = service.list_threads()
        self.assertIsNone(result["threads"][0]["active"])
        self.assertEqual(result["unknown_count"], 1)
        status = service.thread_status(THREAD_ID)
        self.assertIsNone(status["active"])
        self.assertEqual(status["phase"], "unknown")
        self.assertEqual(status["turn_status"], "unknown")

    def test_desktop_owned_send_uses_desktop_connection_without_resuming_second_copy(self):
        service = make_service([{"id": THREAD_ID, "status": {"type": "notLoaded"}}])
        service.desktop_client = mock.Mock()
        service.desktop_client.call_tool.return_value = {"sent": True}
        service._remember_thread({"id": THREAD_ID})
        with mock.patch.object(service, "_open_thread_uri"), mock.patch.object(service, "_status_snapshot", return_value={
            "status_known": True, "turn_id": "native-turn", "turn_status": "inProgress",
        }):
            result = service.send_message(THREAD_ID, "补充要求", open_window=False)
        self.assertTrue(result["queued"])
        self.assertEqual(result["status_source"], "desktop_app")
        service.desktop_client.call_tool.assert_called_once_with(
            "send_message_to_thread",
            {"threadId": THREAD_ID, "hostId": "local", "prompt": "补充要求"},
            THREAD_ID,
        )
        self.assertEqual(service.app_server.requests, [])

    def test_native_status_keeps_authority_when_filling_missing_turn_content(self):
        service = make_service([{"id": THREAD_ID, "turns": [{
            "id": "native-turn", "status": "interrupted",
            "items": [{"type": "agentMessage", "phase": "commentary", "text": "实际进度"}],
        }]}])
        service._remember_thread({"id": THREAD_ID})
        service.desktop_client = mock.Mock()
        service.desktop_client.call_tool.return_value = {
            "thread": {"id": THREAD_ID, "status": {"type": "active"}},
            "turns": [{"id": "native-turn", "status": "inProgress", "items": []}],
        }
        result = service.thread_status(THREAD_ID)
        self.assertTrue(result["active"])
        self.assertEqual(result["turn_status"], "inProgress")
        self.assertEqual(result["latest_commentary"], "实际进度")

    def test_native_send_failure_never_falls_back_to_second_process(self):
        service = make_service()
        service._remember_thread({"id": THREAD_ID})
        service.desktop_client = mock.Mock()
        service.desktop_client.call_tool.side_effect = MODULE.BridgeError("delivery uncertain")
        with self.assertRaisesRegex(MODULE.BridgeError, "delivery uncertain"):
            service.send_message(THREAD_ID, "只发送一次", open_window=False)
        self.assertEqual(service.app_server.requests, [])

    def test_list_matches_existing_thread_without_reading_conversation_history(self):
        service = make_service(
            [
                {
                    "id": THREAD_ID,
                    "cwd": r"D:\Downloads\xiany-main",
                    "name": "帮我看看此项目内容和构建",
                    "preview": "只读检查",
                    "status": {"type": "notLoaded"},
                    "recencyAt": 10,
                }
            ]
        )
        result = service.list_threads(query="xiany", limit=5)
        self.assertEqual(result["threads"][0]["id"], THREAD_ID)
        self.assertNotIn("turns", result["threads"][0])
        self.assertEqual(service.app_server.requests[0][0], "thread/list")
        self.assertTrue(service.app_server.requests[0][1]["useStateDbOnly"])

    def test_project_search_uses_metadata_and_prefers_the_old_desktop_thread(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "xiany-main"
            (project / ".git").mkdir(parents=True)
            docs = project / "Docs" / "MVP" / "PRD"
            docs.mkdir(parents=True)
            (docs / "overview.md").write_text("仙渊项目总纲", encoding="utf-8")
            service = make_service(
                [
                    {
                        "id": THREAD_ID,
                        "cwd": str(project),
                        "name": "旧任务",
                        "preview": "",
                        "recencyAt": 20,
                    }
                ]
            )
            with mock.patch.object(service, "_search_roots", return_value=[(temp_dir, 5)]):
                result = service.search_projects("仙渊", limit=5)
            self.assertEqual(result["projects"][0]["path"], str(project.resolve()))
            self.assertEqual(result["projects"][0]["threads"][0]["id"], THREAD_ID)

    def test_send_opens_exact_thread_and_starts_app_server_turn(self):
        service = make_service(
            [{"id": THREAD_ID, "cwd": r"D:\Downloads\xiany-main", "name": "旧任务"}]
        )
        with (
            mock.patch.object(service, "_run_cli") as run_cli,
            mock.patch.object(service, "_open_thread_uri") as open_thread,
            mock.patch.object(MODULE.time, "sleep"),
        ):
            result = service.send_message(
                THREAD_ID,
                "继续检查，不要修改",
                "gpt-5.6-sol",
                "ultra",
                True,
            )
        open_thread.assert_called_once_with(THREAD_ID)
        run_cli.assert_not_called()
        methods = [item[0] for item in service.app_server.requests]
        self.assertEqual(methods, ["thread/list", "thread/read", "thread/resume", "turn/start"])
        turn_params = service.app_server.requests[-1][1]
        self.assertEqual(turn_params["threadId"], THREAD_ID)
        self.assertEqual(turn_params["input"], [{"type": "text", "text": "继续检查，不要修改"}])
        self.assertEqual(turn_params["model"], "gpt-5.6-sol")
        self.assertEqual(turn_params["effort"], "ultra")
        self.assertTrue(result["queued"])
        self.assertFalse(result["steered"])
        self.assertEqual(result["turn"]["id"], "turn-safe")

    def test_send_steers_the_active_turn_without_starting_an_overlapping_turn(self):
        service = make_service(
            [
                {
                    "id": THREAD_ID,
                    "cwd": r"D:\Downloads\xiany-main",
                    "name": "运行中的任务",
                    "turns": [
                        {
                            "id": "turn-active",
                            "status": "inProgress",
                            "items": [],
                        }
                    ],
                }
            ]
        )
        with mock.patch.object(service, "_open_thread_uri"):
            result = service.send_message(THREAD_ID, "把日志也检查一下", open_window=False)
        methods = [item[0] for item in service.app_server.requests]
        self.assertEqual(methods, ["thread/list", "thread/read", "turn/steer"])
        steer = service.app_server.requests[-1][1]
        self.assertEqual(steer["expectedTurnId"], "turn-active")
        self.assertEqual(steer["input"][0]["text"], "把日志也检查一下")
        self.assertTrue(result["steered"])
        self.assertEqual(result["turn"]["id"], "turn-active")

    def test_immediate_follow_up_uses_live_cache_before_state_db_indexes_thread(self):
        service = make_service()
        service._live_threads = {
            THREAD_ID: {
                "id": THREAD_ID,
                "cwd": r"D:\Downloads\xiany-main",
                "name": "刚创建的任务",
                "preview": "",
                "status": {"type": "active"},
            }
        }
        service.app_server.turn_states[THREAD_ID] = {
            "thread_id": THREAD_ID,
            "turn_id": "turn-live",
            "status": "inProgress",
            "active": True,
            "revision": 1,
        }
        service.app_server.fail_thread_read = True
        result = service.send_message(THREAD_ID, "立即追加", open_window=False)
        self.assertEqual(
            [item[0] for item in service.app_server.requests],
            ["thread/read", "turn/steer"],
        )
        self.assertTrue(result["steered"])
        self.assertEqual(result["turn"]["id"], "turn-live")

    def test_existing_desktop_thread_defaults_to_sol_max(self):
        service = make_service(
            [{"id": THREAD_ID, "cwd": r"D:\Downloads\xiany-main", "name": "旧任务"}]
        )
        with (
            mock.patch.object(service, "_open_thread_uri"),
            mock.patch.object(MODULE.time, "sleep"),
        ):
            service.send_message(THREAD_ID, "继续", open_window=False)
        turn_params = service.app_server.requests[-1][1]
        self.assertEqual(turn_params["model"], "gpt-5.6-sol")
        self.assertEqual(turn_params["effort"], "max")

    def test_new_thread_requires_an_explicit_existing_windows_directory(self):
        service = make_service()
        with self.assertRaisesRegex(MODULE.BridgeError, "absolute Windows"):
            service.create_thread("/mnt/d/Downloads/xiany-main", "hello")
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                mock.patch.object(service, "_run_cli") as run_cli,
                mock.patch.object(service, "_open_thread_uri"),
                mock.patch.object(MODULE.time, "sleep"),
            ):
                result = service.create_thread(temp_dir, "hello", "gpt-5.6-terra", "max")
            self.assertFalse(service.app_server.restarted)
            self.assertEqual(service.app_server.requests[0][0], "thread/start")
            self.assertEqual(service.app_server.requests[0][1]["approvalsReviewer"], "user")
            self.assertEqual(service.app_server.requests[1][0], "turn/start")
            self.assertEqual(service.app_server.requests[1][1]["effort"], "max")
            run_cli.assert_not_called()
            self.assertTrue(result["created"])

    def test_approval_requests_are_scoped_redacted_and_single_use(self):
        client = MODULE.CodexAppServer(r"C:\Program Files\OpenAI\codex.exe")
        client._record_approval({
            "id": 77,
            "method": "item/commandExecution/requestApproval",
            "params": {
                "threadId": THREAD_ID,
                "turnId": "turn-safe",
                "itemId": "item-safe",
                "reason": "需要管理员确认",
                "command": "curl -H Authorization:Bearer secret-value https://example.invalid",
            },
        })
        pending = client.pending_approvals(THREAD_ID)
        self.assertEqual(len(pending), 1)
        self.assertNotIn("secret-value", str(pending))
        with mock.patch.object(client, "_write") as write:
            result = client.resolve_approval(pending[0]["approval_id"], "accept")
        write.assert_called_once_with({"id": 77, "result": {"decision": "accept"}})
        self.assertTrue(result["resolved"])
        self.assertEqual(client.pending_approvals(THREAD_ID), [])
        with self.assertRaisesRegex(MODULE.BridgeError, "not found"):
            client.resolve_approval(pending[0]["approval_id"], "accept")

    def test_permissions_approval_supports_accept_for_session(self):
        client = MODULE.CodexAppServer(r"C:\Program Files\OpenAI\codex.exe")
        client._record_approval({
            "id": 78,
            "method": "permissions/requestApproval",
            "params": {
                "threadId": THREAD_ID,
                "turnId": "turn-safe",
                "reason": "需要额外目录权限",
                "permissions": {"fileSystem": {"read": [r"D:\Downloads"]}},
                "availableDecisions": ["accept", "acceptForSession", "decline"],
            },
        })
        pending = client.pending_approvals(THREAD_ID)
        self.assertEqual(pending[0]["kind"], "permissions")
        self.assertIn("acceptForSession", pending[0]["available_decisions"])
        with mock.patch.object(client, "_write") as write:
            result = client.resolve_approval(pending[0]["approval_id"], "acceptForSession")
        write.assert_called_once_with({"id": 78, "result": {"decision": "acceptForSession"}})
        self.assertEqual(result["decision"], "acceptForSession")

    def test_archive_never_deletes(self):
        service = make_service(
            [{"id": THREAD_ID, "cwd": r"D:\Downloads\xiany-main", "name": "旧任务"}]
        )
        with mock.patch.object(service, "_run_cli") as run_cli:
            result = service.archive_thread(THREAD_ID)
        run_cli.assert_not_called()
        self.assertEqual(service.app_server.requests[-1][0], "thread/archive")
        self.assertEqual(service.app_server.requests[-1][1], {"threadId": THREAD_ID})
        self.assertEqual(result["deleted"], False)

    def test_screenshot_runs_fixed_helper_and_returns_a_bounded_jpeg(self):
        service = make_service()
        raw = b"\xff\xd8\xffsafe-jpeg"

        def fake_run(arguments, **_kwargs):
            output = Path(arguments[arguments.index("-OutputPath") + 1])
            output.write_bytes(raw)
            return MODULE.subprocess.CompletedProcess(
                arguments,
                0,
                stdout=b"1920x1080\r\n",
                stderr=b"",
            )

        with mock.patch.object(MODULE.subprocess, "run", side_effect=fake_run) as run:
            result = service.capture_screenshot()
        arguments = run.call_args.args[0]
        self.assertIn("-File", arguments)
        self.assertTrue(arguments[arguments.index("-File") + 1].endswith("capture_screen.ps1"))
        self.assertEqual(result["dimensions"], "1920x1080")
        self.assertEqual(base64.b64decode(result["image_base64"]), raw)
        self.assertLessEqual(result["size"], MODULE.MAX_SCREENSHOT_BYTES)

    def test_screenshot_dispatch_has_no_user_supplied_command(self):
        service = make_service()
        with mock.patch.object(
            service,
            "capture_screenshot",
            return_value={"captured": True},
        ) as capture:
            result = service.dispatch({"action": "capture_screenshot", "command": "whoami"})
        capture.assert_called_once_with()
        self.assertTrue(result["captured"])

    def test_luna_ultra_and_unknown_actions_are_rejected(self):
        with self.assertRaisesRegex(MODULE.BridgeError, "does not support ultra"):
            MODULE.validate_model_effort("gpt-5.6-luna", "ultra")
        with self.assertRaisesRegex(MODULE.BridgeError, "unsupported desktop"):
            make_service().dispatch({"action": "shell", "command": "whoami"})

    def test_internal_approval_actions_are_fixed_and_thread_scoped(self):
        service = make_service()
        pending = service.dispatch({"action": "list_approvals", "thread_id": THREAD_ID})
        self.assertEqual(pending["approvals"][0]["thread_id"], THREAD_ID)
        resolved = service.dispatch({"action": "respond_approval", "approval_id": "approval-safe", "decision": "decline"})
        self.assertEqual(resolved["decision"], "decline")

    def test_thread_status_returns_current_turn_progress_and_final_answer(self):
        service = make_service(
            [
                {
                    "id": THREAD_ID,
                    "cwd": r"D:\Downloads\xiany-main",
                    "name": "已完成任务",
                    "turns": [
                        {
                            "id": "turn-finished",
                            "status": "completed",
                            "items": [
                                {"type": "agentMessage", "phase": "commentary", "text": "正在验证"},
                                {"type": "agentMessage", "phase": "final_answer", "text": "验证通过"},
                            ],
                        }
                    ],
                }
            ]
        )
        result = service.thread_status(THREAD_ID)
        self.assertFalse(result["active"])
        self.assertEqual(result["phase"], "completed")
        self.assertEqual(result["turn_id"], "turn-finished")
        self.assertEqual(result["latest_commentary"], "正在验证")
        self.assertEqual(result["final_response"], "验证通过")
        self.assertEqual(result["pending_approval_count"], 1)

    def test_service_is_loopback_only_and_has_no_shell_execution_entry(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn('BRIDGE_HOST = "127.0.0.1"', source)
        self.assertNotIn("shell=True", source)
        self.assertNotIn("os.system", source)
        self.assertNotIn('action == "delete_thread"', source)

    def test_local_environment_loader_accepts_only_whitelisted_keys_and_never_overrides(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / "bridge.env"
            env_path.write_text(
                "QQ_DESKTOP_BRIDGE_TOKEN=" + ("z" * 48) + "\nQQ_DESKTOP_BRIDGE_PORT=36200\n",
                encoding="utf-8",
            )
            with mock.patch.dict(MODULE.os.environ, {"QQ_DESKTOP_BRIDGE_PORT": "40000"}, clear=False):
                MODULE.os.environ.pop("QQ_DESKTOP_BRIDGE_TOKEN", None)
                MODULE.load_local_environment(env_path)
                self.assertEqual(MODULE.os.environ["QQ_DESKTOP_BRIDGE_PORT"], "40000")
                self.assertEqual(len(MODULE.os.environ["QQ_DESKTOP_BRIDGE_TOKEN"]), 48)
            env_path.write_text("UNSAFE_COMMAND=whoami\n", encoding="utf-8")
            with self.assertRaisesRegex(MODULE.BridgeError, "unsupported key"):
                MODULE.load_local_environment(env_path)


class ExecutableUpdateTests(unittest.TestCase):
    def test_removed_executable_is_rediscovered_before_starting_app_server(self):
        app = MODULE.CodexAppServer('removed-version/codex.exe')
        process = mock.Mock()
        with mock.patch.object(MODULE.subprocess, 'Popen', side_effect=[FileNotFoundError('old executable removed'),process]) as spawn, \
             mock.patch.object(MODULE, 'locate_codex_exe', return_value='new-version/codex.exe'), \
             mock.patch.object(MODULE.threading, 'Thread'), \
             mock.patch.object(app, '_rpc'), mock.patch.object(app, '_notify'):
            app._spawn()
        self.assertEqual(spawn.call_args.args[0],['new-version/codex.exe','app-server'])
        self.assertEqual(app.codex_exe,'new-version/codex.exe')


if __name__ == "__main__":
    unittest.main()
