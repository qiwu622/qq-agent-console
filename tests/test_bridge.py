from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugin" / "astrbot_plugin_codex_qq_bridge"
PACKAGE = "astrbot_plugin_codex_qq_bridge"


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package

astrbot = types.ModuleType("astrbot")
astrbot_api = types.ModuleType("astrbot.api")
astrbot_api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
astrbot.api = astrbot_api
sys.modules["astrbot"] = astrbot
sys.modules["astrbot.api"] = astrbot_api
sys.modules["aiohttp"] = types.ModuleType("aiohttp")
class ClientConnectionError(ConnectionError):
    pass
class ClientSSLError(ClientConnectionError):
    pass
class ClientPayloadError(Exception):
    pass
sys.modules["aiohttp"].ClientConnectionError = ClientConnectionError
sys.modules["aiohttp"].ClientSSLError = ClientSSLError
sys.modules["aiohttp"].ClientPayloadError = ClientPayloadError

connector = types.ModuleType("astrbot_plugin_hapi_connector")
client_mod = types.ModuleType("astrbot_plugin_hapi_connector.hapi_client")
client_mod.AsyncHapiClient = object
connector.file_ops = types.SimpleNamespace()
connector.session_ops = types.SimpleNamespace()
connector.formatters = types.SimpleNamespace(extract_text_preview=lambda content, max_len=0: None)
sys.modules["astrbot_plugin_hapi_connector"] = connector
sys.modules["astrbot_plugin_hapi_connector.hapi_client"] = client_mod

store_mod = load_module(f"{PACKAGE}.store", "store.py")
runtime_mod = load_module(f"{PACKAGE}.bridge_runtime", "bridge_runtime.py")
BridgeStore = store_mod.BridgeStore
CodexBridgeRuntime = runtime_mod.CodexBridgeRuntime
stream_mod = load_module(f"{PACKAGE}.stream_io", "stream_io.py")
StreamLimitExceeded = stream_mod.StreamLimitExceeded
read_stream_limited = stream_mod.read_stream_limited


class FakeChunkedStream:
    def __init__(self, chunks):
        self.chunks = chunks

    async def iter_chunked(self, _size):
        for chunk in self.chunks:
            yield chunk


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_all_chunks_to_eof(self):
        chunks = [b"a" * 8192, b"b" * 8192, b"c" * 17]
        result = await read_stream_limited(FakeChunkedStream(chunks), 20000)
        self.assertEqual(result, b"".join(chunks))

    async def test_rejects_stream_over_limit(self):
        with self.assertRaises(StreamLimitExceeded):
            await read_stream_limited(FakeChunkedStream([b"a" * 8, b"b" * 8]), 10)


class StoreTests(unittest.TestCase):
    def test_chat_history_and_tokens_are_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BridgeStore(str(Path(tmp) / "bridge.db"))
            one = store.ensure_chat("qq:group:1", "group", "1")
            two = store.ensure_chat("qq:group:2", "group", "2")
            self.assertNotEqual(one["workspace_id"], two["workspace_id"])
            store.add_message(
                umo=one["umo"], message_id="m1", sender_id="u1", sender_name="A",
                sent_at=1, text="one", attachments=[],
            )
            store.add_message(
                umo=two["umo"], message_id="m2", sender_id="u2", sender_name="B",
                sent_at=2, text="two", attachments=[],
            )
            self.assertEqual([m["text"] for m in store.recent_messages(one["umo"])], ["one"])
            token = store.issue_context_token(one["umo"], ttl_seconds=60)
            self.assertEqual(store.verify_context_token(token), one["umo"])
            store.revoke_context_token(token)
            self.assertIsNone(store.verify_context_token(token))

    def test_attachment_cannot_cross_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BridgeStore(str(Path(tmp) / "bridge.db"))
            store.ensure_chat("a", "private", "1")
            store.ensure_chat("b", "private", "2")
            store.add_message(
                umo="a", message_id="m", sender_id="1", sender_name="A", sent_at=1,
                text="file", attachments=[{"kind": "url", "url": "https://example.test/a.png", "name": "a.png"}],
            )
            attachment = store.recent_messages("a")[0]["attachments"][0]
            self.assertIsNotNone(store.attachment_source("a", attachment["id"]))
            self.assertIsNone(store.attachment_source("b", attachment["id"]))


class OutputTests(unittest.TestCase):
    def test_contract_and_workspace_validation(self):
        result = CodexBridgeRuntime.parse_output(
            "[[QQ_REPLY]]你好[[/QQ_REPLY]]\n"
            "[[HAPI_IMAGE:/srv/qqcodex/chats/abc/p.png]]\n"
            "[[HAPI_FILE:../../etc/passwd]]\n"
            "[[HAPI_FILE:report.pdf]]",
            "/srv/qqcodex/chats/abc",
        )
        self.assertEqual(result.text, "你好")
        self.assertEqual(result.images, ["/srv/qqcodex/chats/abc/p.png"])
        self.assertEqual(result.files, ["/srv/qqcodex/chats/abc/report.pdf"])


class MachineSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def _select(self, config, machines, mode="normal", preferred_name=""):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = config
        original = getattr(runtime_mod.session_ops, "fetch_machines", None)

        async def fetch_machines(_client):
            return machines

        runtime_mod.session_ops.fetch_machines = fetch_machines
        try:
            return await runtime._select_machine(object(), mode, preferred_name)
        finally:
            if original is None:
                delattr(runtime_mod.session_ops, "fetch_machines")
            else:
                runtime_mod.session_ops.fetch_machines = original

    async def test_public_sessions_prefer_pc_even_if_server_is_listed_first(self):
        machines = [
            {"id": "server", "hostname": "qq-public", "metadata": {"host": "qq-public"}},
            {"id": "pc", "hostname": "qq-pc", "metadata": {"host": "qq-pc"}},
        ]
        selected = await self._select({}, machines)
        self.assertEqual(selected["id"], "pc")

    async def test_public_sessions_fall_back_to_server(self):
        machines = [
            {"id": "server", "hostname": "qq-public", "metadata": {"host": "qq-public"}},
        ]
        selected = await self._select({}, machines)
        self.assertEqual(selected["id"], "server")

    async def test_server_mode_never_selects_public_workers(self):
        machines = [
            {"id": "pc", "hostname": "qq-pc", "metadata": {"host": "qq-pc"}},
            {"id": "admin", "hostname": "server-admin", "metadata": {"host": "server-admin", "homeDir": "/root"}},
        ]
        selected = await self._select({}, machines, mode="server")
        self.assertEqual(selected["id"], "admin")

    async def test_pc_admin_selects_only_its_dedicated_worker(self):
        machines = [
            {"id": "public", "hostname": "qq-pc", "metadata": {"host": "qq-pc"}},
            {"id": "server", "hostname": "server-admin", "metadata": {"host": "server-admin"}},
            {"id": "pc-admin", "hostname": "pc-admin", "metadata": {"host": "pc-admin"}},
        ]
        selected = await self._select({}, machines, mode="pc_admin")
        self.assertEqual(selected["id"], "pc-admin")

    async def test_pc_admin_does_not_fall_back_to_public_or_server_workers(self):
        machines = [
            {"id": "public", "hostname": "qq-pc", "metadata": {"host": "qq-pc"}},
            {"id": "server", "hostname": "server-admin", "metadata": {"host": "server-admin"}},
        ]
        with self.assertRaisesRegex(RuntimeError, "pc-admin"):
            await self._select({}, machines, mode="pc_admin")


class SessionDefaultsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_ops = {
            name: getattr(runtime_mod.session_ops, name, None)
            for name in (
                "fetch_session_detail",
                "resume_session",
                "set_model_mode",
                "set_codex_reasoning_effort",
                "spawn_session",
                "rename_session",
                "fetch_messages",
                "abort_session",
                "archive_session",
            )
        }
        self.original_sleep = runtime_mod.asyncio.sleep

    def tearDown(self):
        for name, value in self.original_ops.items():
            if value is None:
                try:
                    delattr(runtime_mod.session_ops, name)
                except AttributeError:
                    pass
            else:
                setattr(runtime_mod.session_ops, name, value)
        runtime_mod.asyncio.sleep = self.original_sleep

    @staticmethod
    def runtime(config=None):
        instance = object.__new__(CodexBridgeRuntime)
        instance.config = config or {}
        instance.store = types.SimpleNamespace(
            set_session=lambda *args: None,
            update_admin_task=lambda *args, **kwargs: None,
            audit=lambda *args, **kwargs: None,
        )
        instance._monotonic = runtime_mod.time.monotonic
        return instance

    async def test_active_historical_session_gets_defaults_before_reuse(self):
        calls = []

        async def fetch_detail(_client, sid):
            return {"active": True, "id": sid}

        async def set_model(_client, sid, model):
            calls.append(("model", sid, model))
            return True, "ok"

        async def set_effort(_client, sid, effort):
            calls.append(("effort", sid, effort))
            return True, "ok"

        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.set_model_mode = set_model
        runtime_mod.session_ops.set_codex_reasoning_effort = set_effort
        runtime = self.runtime()
        chat = {"umo": "qq:group:1", "peer_id": "1", "public_session_id": "old"}

        sid = await runtime._ensure_session(object(), chat, "normal", "/workspace")

        self.assertEqual(sid, "old")
        self.assertEqual(calls, [
            ("model", "old", "gpt-5.6-sol"),
            ("effort", "old", "max"),
        ])

    async def test_publishes_active_hapi_context_for_scoped_tools(self):
        published = []
        runtime = self.runtime()
        runtime.run_context_callback = lambda umo, run: published.append((umo, run))
        client = object()

        await runtime._publish_run_context(
            "qq:group:1", client, "sid-1", "/workspace", "normal"
        )

        self.assertEqual(published[0][0], "qq:group:1")
        self.assertIs(published[0][1]["client"], client)
        self.assertEqual(published[0][1]["session_id"], "sid-1")
        self.assertEqual(published[0][1]["workspace"], "/workspace")

    async def test_inactive_historical_session_gets_defaults_after_resume(self):
        calls = []

        async def fetch_detail(_client, _sid):
            return {"active": False}

        async def resume(_client, sid):
            calls.append(("resume", sid))
            return True, "ok", "resumed"

        async def set_model(_client, sid, model):
            calls.append(("model", sid, model))
            return True, "ok"

        async def set_effort(_client, sid, effort):
            calls.append(("effort", sid, effort))
            return True, "ok"

        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.resume_session = resume
        runtime_mod.session_ops.set_model_mode = set_model
        runtime_mod.session_ops.set_codex_reasoning_effort = set_effort
        runtime = self.runtime()
        chat = {"umo": "qq:private:1", "peer_id": "1", "public_session_id": "old"}

        sid = await runtime._ensure_session(object(), chat, "normal", "/workspace")

        self.assertEqual(sid, "resumed")
        self.assertEqual(chat["public_session_id"], "resumed")
        self.assertEqual(calls, [
            ("resume", "old"),
            ("model", "resumed", "gpt-5.6-sol"),
            ("effort", "resumed", "max"),
        ])

    async def test_new_session_explicitly_uses_sol_max(self):
        captured = {}

        async def spawn(_client, _machine, _workspace, _agent, **kwargs):
            captured.update(kwargs)
            return True, "ok", "new"

        async def rename(_client, _sid, _label):
            return True, "ok"

        runtime_mod.session_ops.spawn_session = spawn
        runtime_mod.session_ops.rename_session = rename
        runtime = self.runtime()

        async def select_machine(_client, _mode, _preferred=""):
            return {"id": "machine"}

        runtime._select_machine = select_machine
        chat = {"umo": "qq:group:1", "peer_id": "1", "public_session_id": ""}

        sid = await runtime._ensure_session(object(), chat, "normal", "/workspace")

        self.assertEqual(sid, "new")
        self.assertEqual(captured["model"], "gpt-5.6-sol")
        self.assertEqual(captured["model_reasoning_effort"], "max")

    async def test_failed_historical_override_is_not_silently_reused(self):
        async def set_model(_client, _sid, _model):
            return False, "inactive"

        async def set_effort(_client, _sid, _effort):
            return True, "ok"

        runtime_mod.session_ops.set_model_mode = set_model
        runtime_mod.session_ops.set_codex_reasoning_effort = set_effort

        with self.assertRaisesRegex(RuntimeError, "历史 Codex 会话"):
            await self.runtime()._apply_session_defaults(object(), "old")

    async def test_active_session_already_on_defaults_is_not_mutated(self):
        async def fetch_detail(_client, sid):
            return {
                "active": True,
                "id": sid,
                "model": "gpt-5.6-sol",
                "modelReasoningEffort": "max",
            }

        async def unexpected(*_args, **_kwargs):
            raise AssertionError("model defaults should not be re-applied")

        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.set_model_mode = unexpected
        runtime_mod.session_ops.set_codex_reasoning_effort = unexpected
        runtime = self.runtime()
        chat = {"umo": "qq:private:1", "peer_id": "1", "public_session_id": "current"}

        sid = await runtime._ensure_session(object(), chat, "normal", "/workspace")

        self.assertEqual(sid, "current")

    async def test_transient_hapi_poll_timeout_is_retried(self):
        calls = 0

        async def fetch_detail(_client, _sid):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise asyncio.TimeoutError()
            return {"thinking": False}

        async def fetch_messages(_client, _sid, limit=100):
            return [
                {
                    "seq": 1,
                    "content": {
                        "role": "agent",
                        "content": {
                            "type": "codex",
                            "data": {"type": "message", "message": "done"},
                        },
                    },
                },
                {
                    "seq": 2,
                    "content": {
                        "role": "agent",
                        "content": {"type": "event", "data": {"type": "ready"}},
                    },
                },
            ]

        async def no_sleep(_seconds):
            return None

        times = iter([0.0, 1.0, 2.0])
        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.fetch_messages = fetch_messages
        runtime_mod.asyncio.sleep = no_sleep
        runtime = self.runtime({"response_timeout": 30})
        runtime._monotonic = lambda: next(times)
        result = await runtime._wait_for_final(
            object(), "session", 0, "server"
        )

        self.assertEqual(result, "done")
        self.assertEqual(calls, 2)

    async def test_output_activity_allows_turn_to_run_past_idle_window(self):
        poll = 0

        async def fetch_detail(_client, _sid):
            return {"thinking": poll < 2}

        async def fetch_messages(_client, _sid, limit=100):
            nonlocal poll
            poll += 1
            messages = [
                {
                    "seq": 1,
                    "content": {
                        "role": "agent",
                        "content": {"type": "codex", "data": {"type": "tool-call"}},
                    },
                }
            ]
            if poll >= 2:
                messages.append(
                    {
                        "seq": 2,
                        "content": {
                            "role": "agent",
                            "content": {"type": "codex", "data": {"type": "tool-call-result"}},
                        },
                    }
                )
            if poll >= 3:
                messages.extend(
                    [
                        {
                            "seq": 3,
                            "content": {
                                "role": "agent",
                                "content": {
                                    "type": "codex",
                                    "data": {"type": "message", "message": "finished"},
                                },
                            },
                        },
                        {
                            "seq": 4,
                            "content": {
                                "role": "agent",
                                "content": {"type": "event", "data": {"type": "ready"}},
                            },
                        },
                    ]
                )
            return messages

        async def no_sleep(_seconds):
            return None

        times = iter([0.0, 100.0, 200.0, 400.0])
        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.fetch_messages = fetch_messages
        runtime_mod.asyncio.sleep = no_sleep
        runtime = self.runtime({"response_timeout": 30})
        runtime._monotonic = lambda: next(times)
        result = await runtime._wait_for_final(
            object(), "session", 0, "server"
        )

        self.assertEqual(result, "finished")
        self.assertEqual(poll, 3)

    async def test_only_continuous_output_inactivity_ends_the_wait(self):
        async def fetch_detail(_client, _sid):
            return {"thinking": True}

        async def fetch_messages(_client, _sid, limit=100):
            return []

        async def no_sleep(_seconds):
            return None

        runtime_mod.session_ops.fetch_session_detail = fetch_detail
        runtime_mod.session_ops.fetch_messages = fetch_messages
        runtime_mod.asyncio.sleep = no_sleep
        runtime = self.runtime({"response_timeout": 30})
        times = iter([0.0, 31.0])
        runtime._monotonic = lambda: next(times)

        with self.assertRaisesRegex(TimeoutError, "no new output for 30 seconds"):
            await runtime._wait_for_final(object(), "session", 0, "server")

    async def test_failed_session_cleanup_is_reported(self):
        async def abort(_client, _sid):
            return False, "abort failed"

        async def archive(_client, _sid):
            return True, "archived"

        runtime_mod.session_ops.abort_session = abort
        runtime_mod.session_ops.archive_session = archive

        ok, description = await self.runtime()._invalidate_session(object(), "session")

        self.assertFalse(ok)
        self.assertIn("abort failed", description)


if __name__ == "__main__":
    unittest.main()
