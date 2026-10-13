import importlib
import json
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'plugin'))
if 'astrbot.api' not in sys.modules:
    sys.modules['astrbot'] = types.ModuleType('astrbot')
    api = types.ModuleType('astrbot.api'); api.logger = logging.getLogger('health-test')
    sys.modules['astrbot.api'] = api
from astrbot_plugin_codex_qq_bridge.context_server import ScopedContextServer
from astrbot_plugin_codex_qq_bridge.transport_health import probe_transport


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_monitor_snapshot_requires_operator_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'admin-panel').mkdir()
            (root/'admin-panel/health-connection.json').write_text(json.dumps({'token':'operator-secret','platformId':'configured-bot'}))
            callback=AsyncMock(return_value={'available':True,'workerState':'running','watches':[]})
            server=ScopedContextServer(types.SimpleNamespace(path=root/'bridge.db'),'127.0.0.1',0,desktop_monitor_reader=callback)
            app=web.Application(); app.router.add_get('/internal/desktop-monitoring',server.desktop_monitoring)
            async with TestClient(TestServer(app)) as client:
                for token in ('','Bearer task-secret'):
                    r=await client.get('/internal/desktop-monitoring',headers={'Authorization':token})
                    self.assertEqual(r.status,401)
                callback.assert_not_awaited()
                r=await client.get('/internal/desktop-monitoring',headers={'Authorization':'Bearer operator-secret'})
                self.assertEqual(r.status,200);self.assertEqual((await r.json())['workerState'],'running')
                self.assertEqual(r.headers['Cache-Control'],'no-store');callback.assert_awaited_once_with()

    async def test_missing_desktop_monitor_reader_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'admin-panel').mkdir()
            (root/'admin-panel/health-connection.json').write_text(json.dumps({'token':'operator-secret'}))
            server=ScopedContextServer(types.SimpleNamespace(path=root/'bridge.db'),'127.0.0.1',0)
            app=web.Application(); app.router.add_get('/internal/desktop-monitoring',server.desktop_monitoring)
            async with TestClient(TestServer(app)) as client:
                r=await client.get('/internal/desktop-monitoring',headers={'Authorization':'Bearer operator-secret'})
                self.assertEqual(r.status,503)

    async def test_real_onebot_status_round_trip_and_failed_ack(self):
        action = AsyncMock(side_effect=lambda name: {'online': True, 'good': True} if name == 'get_status' else {'user_id':123})
        client = types.SimpleNamespace(api=types.SimpleNamespace(call_action=action))
        context = types.SimpleNamespace(get_platform_inst=lambda _: types.SimpleNamespace(get_client=lambda: client))
        result=await probe_transport(context, 'configured-bot')
        self.assertTrue(result['connected']);self.assertEqual(result['accountId'],'123')
        self.assertEqual(action.await_count,2)
        action.assert_any_await('get_status');action.assert_any_await('get_login_info')
        action.side_effect = RuntimeError('private error token')
        result = await probe_transport(context, 'configured-bot')
        self.assertFalse(result['connected']); self.assertNotIn('private', json.dumps(result))

    async def test_task_token_cannot_access_operator_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'admin-panel').mkdir()
            (root / 'admin-panel/health-connection.json').write_text(json.dumps({'token': 'operator-secret', 'platformId': 'configured-bot'}))
            callback = AsyncMock(return_value={'connected': True, 'online': True, 'good': True})
            server = ScopedContextServer(types.SimpleNamespace(path=root/'bridge.db'), '127.0.0.1', 0, health_reader=callback)
            app = web.Application(); app.router.add_get('/internal/transport-health', server.transport_health)
            async with TestClient(TestServer(app)) as client:
                for value in ('', 'Bearer task-secret'):
                    r = await client.get('/internal/transport-health', headers={'Authorization': value})
                    self.assertEqual(r.status, 401)
                callback.assert_not_awaited()
                r = await client.get('/internal/transport-health?platformId=other', headers={'Authorization': 'Bearer operator-secret'})
                self.assertEqual(r.status, 200); self.assertTrue((await r.json())['connected'])
                callback.assert_awaited_once_with('configured-bot')


if __name__ == '__main__': unittest.main()
