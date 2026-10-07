"""Cold spawn may finish after the ordinary API deadline; do not repeat it."""
import asyncio
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest

api = types.ModuleType('astrbot.api'); api.logger = logging.getLogger('test')
sys.modules.setdefault('astrbot', types.ModuleType('astrbot'))
sys.modules['astrbot.api'] = api
path = Path(__file__).resolve().parents[1] / 'reference/astrbot_plugin_hapi_connector/hapi_client.py'
spec = importlib.util.spec_from_file_location('checked_hapi', path)
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)


class SpawnTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_spawn_is_accepted_once_without_relaxing_other_requests(self):
        budgets = []
        class Session:
            closed = False
            async def request(self, method, url, **kwargs):
                budget = kwargs['timeout'].total
                budgets.append(budget)
                # Model a cold runner which acknowledges after 25 seconds.
                if url.endswith('/spawn') and budget < 25: raise asyncio.TimeoutError()
                return types.SimpleNamespace(status=200)
        class Tokens:
            async def get_token(self): return 'test-token'
        client = object.__new__(module.AsyncHapiClient)
        client._session = Session(); client._endpoint = 'http://test'
        client._cf_mgr = None; client._token_mgr = Tokens()
        result = await client.post('/api/machines/test/spawn', json={'agent': 'codex'})
        self.assertEqual(result.status, 200)
        await client.get('/api/sessions/test')
        self.assertEqual(len(budgets), 2, 'A completed spawn must not be retried')
        self.assertGreaterEqual(budgets[0], 25)
        self.assertEqual(budgets[1], 15)


if __name__ == '__main__': unittest.main()
