"""Managed OAuth renewal regression tests with synthetic tokens/processes."""
import asyncio
import base64
import importlib.util
import json
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('oauth_refresh', Path(__file__).resolve().parents[1] / 'oauth_refresh.py')
oauth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oauth)


def token(expiry, **claims):
    payload = base64.urlsafe_b64encode(json.dumps({'exp': expiry, **claims}).encode()).rstrip(b'=').decode()
    return 'synthetic.' + payload + '.not-a-signature'


def auth(expiry, account='fake-account'):
    return {'auth_mode': 'chatgpt', 'tokens': {
        'access_token': token(expiry, email='never-log@example.invalid'),
        'account_id': account, 'refresh_token': 'secret-refresh-never-used-here'}}


class FakeWriter:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def write(self, value):
        message = json.loads(value)
        self.process.sent.append(message)
        if message['method'] == 'initialize' and self.process.mode != 'hang':
            if self.process.mode == 'oversized':
                self.process.stdout.feed_data(b'X' * (oauth.MAX_RPC_LINE + 2) + b'\n')
            elif self.process.mode == 'malformed':
                self.process.stdout.feed_data(b'secret-do-not-log-not-json\n')
            elif self.process.mode == 'notifications_only':
                for _ in range(oauth.MAX_RPC_MESSAGES + 1):
                    self.process.feed({'method': 'account/updated', 'params': {'email': 'secret-email'}})
            else:
                self.process.feed({'method': 'notification', 'params': {'private': 'never-log'}})
                self.process.feed({'id': 1, 'result': {'userAgent': 'synthetic'}})
        if message['method'] == 'account/read':
            self.process.on_refresh()
            if self.process.mode == 'rpc_error':
                self.process.feed({'id': 2, 'error': {'message': 'credential-secret-do-not-log'}})
            elif self.process.mode == 'api_key':
                self.process.feed({'id': 2, 'result': {'account': {'type': 'apiKey'}}})
            elif self.process.mode == 'empty_account':
                self.process.feed({'id': 2, 'result': {'account': None}})
            elif self.process.mode == 'early_eof':
                self.process.stdout.feed_eof()
            else:
                self.process.feed({'id': 2, 'result': {'account': {
                    'type': 'chatgpt', 'email': 'private-email', 'planType': 'private-plan'}}})

    async def drain(self):
        await asyncio.sleep(0)

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, on_refresh, *, mode='normal', ignore_terminate=False):
        self.on_refresh = on_refresh
        self.mode = mode
        self.stdout = asyncio.StreamReader(limit=oauth.MAX_RPC_LINE + 1)
        self.stdin = FakeWriter(self)
        self.sent = []
        self.returncode = None
        self.pid = None  # force the mock's terminate/kill instead of host signals
        self.terminated = self.killed = False
        self.ignore_terminate = ignore_terminate
        self.exited = asyncio.Event()

    def feed(self, value):
        self.stdout.feed_data(json.dumps(value).encode() + b'\n')

    def terminate(self):
        self.terminated = True
        if not self.ignore_terminate:
            self.returncode = -15
            self.exited.set()

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1000
        self.document = auth(1100)
        self.after_refresh = auth(5000)
        self.calls = []
        self.processes = []
        self.mode = 'normal'
        self.ignore_terminate = False

        async def factory(*args, **kwargs):
            self.calls.append((args, kwargs))
            await asyncio.sleep(0)
            process = FakeProcess(lambda: setattr(self, 'document', self.after_refresh), mode=self.mode,
                                  ignore_terminate=self.ignore_terminate)
            self.processes.append(process)
            return process

        self.loader = oauth.RefreshingAuthLoader('/synthetic/auth.json', subprocess_factory=factory,
            clock=lambda: self.now, auth_reader=lambda path: self.document,
            timeout=.05, cleanup_timeout=.01, failure_cooldown=30)

    async def test_fresh_token_skips_cli_and_returns_no_refresh_or_identity_claims(self):
        self.document = auth(5000)
        value = await self.loader()
        self.assertEqual(set(value), {'access_token', 'account_id'})
        self.assertEqual(self.calls, [])
        self.assertNotIn('email', value)
        self.assertNotIn('refresh_token', value)

    async def test_boundary_120_seconds_refreshes_with_exact_protocol(self):
        self.document = auth(self.now + 120)
        value = await self.loader()
        self.assertEqual(value['access_token'], self.after_refresh['tokens']['access_token'])
        self.assertEqual(self.calls[0][0], (oauth.CLI, 'app-server', '--listen', 'stdio://'))
        self.assertEqual(self.calls[0][1]['stderr'], asyncio.subprocess.DEVNULL)
        methods = [item['method'] for item in self.processes[0].sent]
        self.assertEqual(methods, ['initialize', 'initialized', 'account/read'])
        self.assertEqual(self.processes[0].sent[-1]['params'], {'refreshToken': True})
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.processes[0].terminated)
        self.assertTrue(self.processes[0].stdin.closed)
        self.assertNotIn('secret-refresh', json.dumps(self.processes[0].sent))

    async def test_twenty_concurrent_callers_share_one_refresh(self):
        results = await asyncio.gather(*(self.loader() for _ in range(20)))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(all(value == results[0] for value in results))

    async def test_failed_refresh_is_singleflight_and_fixed_safe_error(self):
        self.mode = 'rpc_error'
        self.after_refresh = auth(1100)
        results = await asyncio.gather(*(self.loader() for _ in range(10)), return_exceptions=True)
        self.assertEqual(len(self.calls), 1)
        for value in results:
            self.assertIsInstance(value, oauth.AuthRefreshUnavailable)
            self.assertEqual(str(value), 'ACCOUNT_REFRESH_UNAVAILABLE')
            self.assertTrue(value.__suppress_context__ or value.__context__ is None)
        self.now += 31
        with self.assertRaises(oauth.AuthRefreshUnavailable):
            await self.loader()
        self.assertEqual(len(self.calls), 2)

    async def test_external_fresh_file_recovers_immediately_during_failure_cooldown(self):
        self.mode = 'rpc_error'
        self.after_refresh = auth(1100)
        with self.assertRaises(oauth.AuthRefreshUnavailable):
            await self.loader()
        self.document = auth(5000)
        value = await self.loader()
        self.assertEqual(value['access_token'], self.document['tokens']['access_token'])
        self.assertEqual(len(self.calls), 1)

    async def test_timeout_terminates_and_kills_if_needed(self):
        self.mode = 'hang'
        self.ignore_terminate = True
        with self.assertRaises(oauth.AuthRefreshUnavailable):
            await self.loader()
        process = self.processes[0]
        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)
        self.assertIsNotNone(process.returncode)
        self.assertTrue(process.stdin.closed)
        self.assertEqual(len(self.calls), 1)

    async def test_cancellation_cleans_owned_process(self):
        self.mode = 'hang'
        self.ignore_terminate = True
        task = asyncio.create_task(self.loader())
        for _ in range(100):
            if self.processes:
                break
            await asyncio.sleep(.001)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.processes[0].killed)
        self.assertIsNotNone(self.processes[0].returncode)

    async def test_invalid_account_malformed_rpc_and_eof_are_sanitized(self):
        for mode in ('api_key', 'empty_account', 'malformed', 'early_eof', 'oversized', 'notifications_only'):
            self.mode = mode
            self.document = auth(1100)
            self.loader._retry_after = 0
            with self.assertRaises(oauth.AuthRefreshUnavailable) as caught:
                await self.loader()
            self.assertEqual(str(caught.exception), 'ACCOUNT_REFRESH_UNAVAILABLE')
            self.assertIsNotNone(self.processes[-1].returncode)

    async def test_refresh_success_requires_fresh_file_and_same_account(self):
        for document in (auth(1000), auth(1100), auth(5000, account='unexpected-account')):
            self.after_refresh = document
            self.document = auth(1100)
            self.loader._retry_after = 0
            with self.assertRaises(oauth.AuthRefreshUnavailable):
                await self.loader()

    async def test_invalid_auth_or_jwt_never_spawns_cli(self):
        samples = [None, {'auth_mode': 'apikey'}, {'auth_mode': 'chatgpt', 'tokens': None}]
        for expiry in (True, '5000', float('inf'), None):
            samples.append(auth(expiry))
        bad = auth(5000)
        bad['tokens']['access_token'] = 'not-a-jwt'
        samples.append(bad)
        for document in samples:
            self.document = document
            with self.assertRaises(oauth.AuthRefreshUnavailable):
                await self.loader()
        self.assertEqual(self.calls, [])

    async def test_reader_and_spawn_exceptions_have_fixed_public_error(self):
        def reader(path):
            raise OSError('token=secret /private/account/path')
        self.loader.auth_reader = reader
        with self.assertRaises(oauth.AuthRefreshUnavailable) as caught:
            await self.loader()
        self.assertEqual(str(caught.exception), 'ACCOUNT_REFRESH_UNAVAILABLE')
        self.loader.auth_reader = lambda path: self.document

        async def factory(*args, **kwargs):
            raise RuntimeError('token=secret account=private')
        self.loader.subprocess_factory = factory
        with self.assertRaises(oauth.AuthRefreshUnavailable) as caught:
            await self.loader()
        self.assertEqual(str(caught.exception), 'ACCOUNT_REFRESH_UNAVAILABLE')

    async def test_async_auth_reader_supported(self):
        self.document = auth(5000)
        async def reader(path):
            await asyncio.sleep(0)
            return self.document
        self.loader.auth_reader = reader
        self.assertEqual((await self.loader())['account_id'], 'fake-account')


if __name__ == '__main__':
    unittest.main()
