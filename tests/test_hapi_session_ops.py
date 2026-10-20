from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "reference" / "astrbot_plugin_hapi_connector"
PACKAGE = "hapi_connector_under_test"

package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package
client_module = types.ModuleType(f"{PACKAGE}.hapi_client")
client_module.AsyncHapiClient = object
sys.modules[client_module.__name__] = client_module

spec = importlib.util.spec_from_file_location(f"{PACKAGE}.session_ops", ROOT / "session_ops.py")
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = module
spec.loader.exec_module(module)


class FakeResponse:
    def __init__(self, status: int, *, text: str = "", data: dict | None = None):
        self.status = status
        self.ok = 200 <= status < 300
        self._text = text
        self._data = data or {}

    async def text(self):
        return self._text

    async def json(self):
        return self._data

    def release(self):
        return None

    def raise_for_status(self):
        if not self.ok:raise RuntimeError(self.status)


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, path, json):
        self.calls.append((path, json))
        return self.responses.pop(0)

    async def get(self,path,params=None):
        self.calls.append((path,params))
        return self.responses.pop(0)


class HapiSessionOpsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_sleep = module.asyncio.sleep

        async def no_sleep(_seconds):
            return None

        module.asyncio.sleep = no_sleep

    async def asyncTearDown(self):
        module.asyncio.sleep = self.original_sleep

    async def test_send_message_retries_conflict_until_session_is_ready(self):
        client = FakeClient([
            FakeResponse(409, text="not ready"),
            FakeResponse(409, text="not ready"),
            FakeResponse(200),
        ])
        ok, description = await module.send_message(client, "session-1", "hello")
        self.assertTrue(ok)
        self.assertIn("sent", description)
        self.assertEqual(len(client.calls), 3)
        self.assertEqual(len({c[1]['localId'] for c in client.calls}),1)

    async def test_steer_acceptance_is_distinct_from_queue_and_unknown(self):
        for response,expected in [({'queuedLocalIds':['x']},'queued'),({'indeterminateLocalIds':['x']},'indeterminate'),({'invokedLocalMessages':[{'localId':'x','invokedAt':1}]},'invoked'),({},'unknown')]:
            client=FakeClient([FakeResponse(200,data=response)])
            self.assertEqual(await module.delivery_state(client,'session','x'),expected)

    async def test_send_message_does_not_retry_non_conflict(self):
        client = FakeClient([FakeResponse(500, text="failed")])
        ok, description = await module.send_message(client, "session-1", "hello")
        self.assertFalse(ok)
        self.assertIn("500", description)
        self.assertEqual(len(client.calls), 1)

    async def test_codex_steer_uses_stored_message_id_and_explicit_rpc(self):
        client=FakeClient([FakeResponse(200,data={'messages':[{'id':'stored-id','localId':'local'}]}),
                           FakeResponse(200,data={'status':'steered'})])
        self.assertEqual(await module.steer_queued_message(client,'s','local'),'steered')
        self.assertEqual(client.calls[-1],('/api/sessions/s/messages/stored-id/steer',{}))

    async def test_steer_http_200_failure_is_not_acceptance(self):
        for body,expected in [({'status':'failed','error':'Steer state is indeterminate'},'indeterminate'),
                              ({'status':'failed','error':'No active steerable turn'},'not_ready')]:
            client=FakeClient([FakeResponse(200,data={'messages':[{'id':'id','localId':'local'}]}),
                               FakeResponse(200,data=body)])
            self.assertEqual(await module.steer_queued_message(client,'s','local'),expected)

    async def test_steer_does_not_repost_message_when_absent(self):
        client=FakeClient([FakeResponse(200,data={'messages':[]})])
        self.assertEqual(await module.steer_queued_message(client,'s','local'),'not_ready')
        self.assertEqual(len(client.calls),1)

    async def test_spawn_session_passes_optional_codex_model(self):
        client = FakeClient([
            FakeResponse(200, data={"type": "success", "sessionId": "session-2"}),
        ])
        ok, _, sid = await module.spawn_session(
            client,
            "machine-1",
            "/workspace",
            "codex",
            model="gpt-5.6-sol",
        )
        self.assertTrue(ok)
        self.assertEqual(sid, "session-2")
        self.assertEqual(client.calls[0][1]["model"], "gpt-5.6-sol")


if __name__ == "__main__":
    unittest.main()
