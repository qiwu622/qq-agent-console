"""Exercise real HTTP health probes: login expiry must never look healthy."""
import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import ClientSession, web, CookieJar
from aiohttp.test_utils import TestServer, TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra.admin_panel.health import HealthProbes


class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cfg = self.root / 'napcat.json'
        self.cfg.write_text(json.dumps({'token': 'never-expose-secret'}))
        self.connection = self.root / 'health-connection.json'
        self.connection.write_text(json.dumps({'token': 'operator-health-token', 'platformId': 'bot'}))
        self.logged_in = False
        self.offline = False
        self.onebot_online = False
        self.wrong_account = False
        self.transport_account = '123'
        self.auth_calls = 0
        async def handler(request):
            if request.path == '/api/auth/login':
                self.auth_calls += 1
                payload = await request.json()
                assert payload['hash'] == hashlib.sha256(b'never-expose-secret.napcat').hexdigest()
                return web.json_response({'code': 0, 'data': {'Credential': 'session-secret'}})
            if request.path.startswith('/api/'):
                assert request.headers.get('Authorization') == 'Bearer session-secret'
            if request.path.endswith('CheckLoginStatus'):
                return web.json_response({'code': 0, 'data': {'isLogin': self.logged_in, 'isOffline': self.offline, 'qrcodeurl': 'secret-login-url', 'loginError': ''}})
            if request.path.endswith('GetQQLoginInfo'):
                return web.json_response({'code': 0, 'data': {'uin': 'wrong' if self.wrong_account else '123', 'online': self.logged_in}})
            if request.path == '/internal/transport-health':
                assert request.headers.get('Authorization') == 'Bearer operator-health-token'
                return web.json_response({'connected': self.onebot_online, 'online': self.onebot_online, 'good': self.onebot_online, 'accountId': self.transport_account})
            if request.path == '/health':
                return web.json_response({'ok': True, 'service': 'desktop-codex-bridge'})
            return web.json_response({'code': 0, 'data': None})
        app = web.Application(); app.router.add_route('*', '/{tail:.*}', handler)
        self.server = TestServer(app); await self.server.start_server()
        self.http = ClientSession()
        self.probes = HealthProbes({'stateDir': str(self.root), 'health': {
            'napcatConfig': str(self.cfg), 'napcatUrl': str(self.server.make_url('')).rstrip('/'),
            'expectedAccount': '123', 'bridgeUrl': str(self.server.make_url('')).rstrip('/'),
        }}, lambda: {'desktop_codex_endpoint': str(self.server.make_url('')).rstrip('/')})

    async def asyncTearDown(self):
        await self.probes.close(self.http)
        await self.http.close(); await self.server.close(); self.temp.cleanup()

    async def test_expired_login_and_broken_transport_are_not_healthy(self):
        rows = await self.probes.components(self.http, force=True)
        rows = {x['id']: x for x in rows}
        self.assertEqual(rows['qq-account']['status'], 'offline')
        self.assertTrue(rows['qq-account']['actionRequired'])
        self.assertEqual(rows['onebot']['status'], 'offline')
        self.assertNotIn('never-expose-secret', json.dumps(rows))
        self.assertNotIn('secret-login-url', json.dumps(rows))

    async def test_account_and_onebot_have_independent_health(self):
        self.logged_in = True
        rows = {x['id']: x for x in await self.probes.components(self.http, force=True)}
        self.assertEqual(rows['qq-account']['status'], 'healthy')
        self.assertEqual(rows['onebot']['status'], 'offline')
        self.onebot_online = True
        rows = {x['id']: x for x in await self.probes.components(self.http, force=True)}
        self.assertEqual(rows['onebot']['status'], 'healthy')
        self.assertEqual(self.auth_calls, 1)

    async def test_wrong_account_cannot_pass_or_refresh_qr(self):
        self.logged_in = True; self.wrong_account = True
        status = await self.probes.qq_login(self.http)
        self.assertFalse(status['accountMatches'])
        with self.assertRaises(Exception):
            await self.probes.refresh_qr(self.http)

    async def test_online_different_or_unknown_onebot_account_is_not_green(self):
        self.logged_in = True; self.onebot_online = True
        for account in ('456', ''):
            self.transport_account = account
            rows = {x['id']: x for x in await self.probes.components(self.http, force=True)}
            self.assertEqual(rows['qq-account']['status'], 'healthy')
            self.assertEqual(rows['onebot']['status'], 'offline')
            self.assertEqual(rows['onebot']['reasonCode'], 'account_mismatch')

    async def test_authenticated_offline_session_is_not_online_or_replaced(self):
        self.logged_in = True; self.offline = True
        rows = {x['id']: x for x in await self.probes.components(self.http, force=True)}
        self.assertEqual(rows['qq-account']['status'], 'offline')
        status = await self.probes.qq_login(self.http)
        self.assertNotIn('qrImageUrl', status)
        with self.assertRaises(Exception):
            await self.probes.refresh_qr(self.http)

    async def test_missing_configuration_is_unknown_not_healthy(self):
        p = HealthProbes({'stateDir': str(self.root)}, lambda: {})
        rows = await p.components(self.http, force=True)
        self.assertTrue(all(r['status'] == 'unknown' for r in rows))

    async def test_probe_failure_does_not_fail_other_components(self):
        self.probes.config['health']['napcatUrl'] = 'http://127.0.0.1:1'
        self.onebot_online = True
        rows = {x['id']: x for x in await self.probes.components(self.http, force=True)}
        self.assertEqual(rows['qq-account']['status'], 'offline')
        self.assertEqual(rows['onebot']['status'], 'healthy')
        self.assertEqual(rows['windows-bridge']['status'], 'healthy')

    async def test_health_and_qr_routes_are_admin_only_and_refresh_requires_csrf(self):
        from infra.admin_panel.app import create_app, PREFIX
        app = create_app({'stateDir': str(self.root/'panel-api'), 'bridgeDb': str(self.root/'unused.db'),
                          'bridgeConfig': str(self.root/'unused.json'), 'origin': 'https://test.invalid'})
        async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
            for route in ('/health/components', '/qq/login', '/qq/login/qr'):
                r = await client.get(PREFIX+route); self.assertEqual(r.status, 401)
            token, csrf = app['panel'].state.create_session('test-admin')
            client.session.cookie_jar.update_cookies({'qq_panel_session': token})
            r = await client.get(PREFIX+'/qq/login')
            self.assertEqual(r.status, 200); self.assertFalse((await r.json())['configured'])
            r = await client.post(PREFIX+'/qq/login/refresh', headers={'Origin': 'https://test.invalid'}, json={})
            self.assertEqual(r.status, 403)
            r = await client.post(PREFIX+'/qq/login/refresh', headers={'Origin': 'https://test.invalid', 'X-CSRF-Token': csrf}, json={})
            self.assertEqual(r.status, 503)


if __name__ == '__main__': unittest.main()
