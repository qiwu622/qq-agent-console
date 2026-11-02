"""An accepted turn survives a short tunnel outage without being submitted twice."""
import asyncio
import types
import unittest
from unittest.mock import AsyncMock, patch

from test_bridge import CodexBridgeRuntime, runtime_mod
from test_transient_failure import event


class HapiReadRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.runtime = object.__new__(CodexBridgeRuntime)
        r = self.runtime
        r.config = {}
        self.clock = 0
        r._monotonic = lambda: self.clock
        r.permission_callback = AsyncMock(return_value=('approve', None))
        r._report_progress = AsyncMock()
        r._observe = AsyncMock()
        r.store = types.SimpleNamespace(audit=lambda *a, **k: None)
        r.client_for_mode = lambda mode: object()
        r._workspace = AsyncMock(return_value='/workspace')
        r._publish_run_context = AsyncMock()
        r._ensure_session = AsyncMock(return_value='same-session')
        r._upload_sources = AsyncMock(return_value=[])
        self.send = AsyncMock(return_value=(True, 'accepted'))
        self.done = [event(1, 'codex', {'type': 'tool-call', 'name': 'CodexBash'}),
                     event(2, 'codex', {'type': 'message', 'message': '[[QQ_REPLY]]done[[/QQ_REPLY]]'}),
                     event(3, 'event', {'type': 'ready'})]

    async def sleep(self, seconds):
        self.clock += seconds

    def patches(self, detail, messages):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch.object(runtime_mod.session_ops, 'fetch_session_detail', detail, create=True))
        stack.enter_context(patch.object(runtime_mod.session_ops, 'fetch_messages', messages, create=True))
        stack.enter_context(patch.object(runtime_mod.session_ops, 'send_message', self.send, create=True))
        stack.enter_context(patch.object(runtime_mod.asyncio, 'sleep', self.sleep))
        return stack

    async def test_accepted_turn_read_failure_recovers_without_resubmission(self):
        detail = AsyncMock(side_effect=[runtime_mod.aiohttp.ClientConnectionError('connection refused'),
                                        {'thinking': False, 'active': True}, {'thinking': False, 'active': True}])
        messages = AsyncMock(side_effect=[[], asyncio.TimeoutError(), self.done])
        with self.patches(detail, messages):
            result = await self.runtime._run(chat={'umo': 'test'}, mode='server', prompt='original', upload_sources=[])
        self.assertEqual(result.text, 'done')
        self.assertTrue(result.terminal)
        self.send.assert_awaited_once()
        self.assertTrue(all(c.args[1] == 'same-session' for c in messages.await_args_list))
        self.assertIn('recovering', [c.kwargs.get('phase') for c in self.runtime._observe.await_args_list])

    async def test_partial_read_success_cannot_extend_recovery_forever(self):
        detail = AsyncMock(return_value={'thinking': True})
        messages = AsyncMock(side_effect=runtime_mod.aiohttp.ClientConnectionError('reset'))
        with self.patches(detail, messages), self.assertRaisesRegex(runtime_mod.CodexTurnError, '连接中断') as caught:
            await self.runtime._wait_for_final(None, 'same-session', 0, 'server')
        self.assertLessEqual(self.clock, 90)
        self.assertFalse(caught.exception.retryable)
        self.send.assert_not_awaited()

    async def test_auth_and_tls_errors_are_not_retried(self):
        for exc in [RuntimeError('401 unauthorized'), runtime_mod.aiohttp.ClientSSLError('certificate rejected')]:
            detail = AsyncMock(side_effect=exc)
            with self.patches(detail, AsyncMock()), self.assertRaises(type(exc)):
                await self.runtime._wait_for_final(None, 'same-session', 0, 'server')
            detail.assert_awaited_once()
        self.assertEqual(self.clock, 0)

    async def test_permission_write_with_unknown_result_is_never_replayed(self):
        detail = AsyncMock(return_value={'agentState': {'requests': {'p1': {'tool': 'write'}}}})
        approve = AsyncMock(side_effect=runtime_mod.aiohttp.ClientConnectionError('response lost'))
        with self.patches(detail, AsyncMock()), patch.object(runtime_mod.session_ops, 'approve_permission', approve, create=True):
            with self.assertRaises(runtime_mod.aiohttp.ClientConnectionError):
                await self.runtime._wait_for_final(None, 'same-session', 0, 'server')
        approve.assert_awaited_once()
        detail.assert_awaited_once()

    async def test_cancellation_during_outage_is_prompt(self):
        detail = AsyncMock(side_effect=runtime_mod.aiohttp.ClientConnectionError('refused'))
        with self.patches(detail, AsyncMock()), patch.object(runtime_mod.asyncio, 'sleep', AsyncMock(side_effect=asyncio.CancelledError())):
            with self.assertRaises(asyncio.CancelledError):
                await self.runtime._wait_for_final(None, 'same-session', 0, 'server')
        self.send.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
