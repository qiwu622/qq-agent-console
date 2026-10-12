"""Observe the real runtime poll/dispatch seam, without fabricating API timings."""
import asyncio
import json
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch, AsyncMock, Mock
from types import SimpleNamespace

from test_bridge import CodexBridgeRuntime, runtime_mod, load_module

ledger_mod = load_module('astrbot_plugin_codex_qq_bridge.task_ledger', 'task_ledger.py')


def event(seq, kind, **values):
    return {'seq': seq, 'content': {'role': 'agent', 'content': {
        'type': 'event' if kind == 'ready' else 'codex', 'data': {'type': kind, **values}}}}


class RuntimeObservations(unittest.IsolatedAsyncioTestCase):
    async def test_reasoning_display_is_not_counted_as_an_external_tool(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime._observation = ContextVar('display-count', default={'_chat':{'umo':'one'}})
        runtime.observation_callback = None
        await runtime._observe_messages('session', [
            event(1,'tool-call',name='CodexReasoning',id='display'),
            event(2,'tool-call',name='CodexBash',id='actual'),
        ])
        self.assertEqual(runtime._observation.get()['toolCallCount'], 1)

    async def test_poll_deduplicates_tool_events_and_records_real_terminal_boundary(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._observation = ContextVar('observation', default=None)
        samples = []
        runtime.observation_callback = lambda chat, value: samples.append(dict(value))
        runtime._observation.set({'runId':'run-1', '_chat':{'umo':'one'},
                                 'runtimeSubmissionCount':1, 'toolCallCount':0})
        pages = [
            [event(1, 'tool-call', id='tool-a'), event(2, 'tool-call', id='tool-a')],
            [event(1, 'tool-call', id='tool-a'), event(2, 'tool-call', id='tool-a'),
             event(3, 'tool-call-result', id='tool-a'), event(4, 'message', message='391'), event(5, 'ready')],
        ]
        async def details(*a): return {'active':True,'thinking':False}
        async def messages(*a, **kw): return pages.pop(0)
        async def sleep(*a): pass
        with patch.object(runtime_mod.session_ops, 'fetch_session_detail', details, create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_messages', messages, create=True), \
             patch.object(runtime_mod.asyncio, 'sleep', sleep):
            result = await runtime._wait_for_final(None, 'session', 0, 'normal')
        self.assertEqual(result, '391')
        self.assertEqual(samples[-1]['toolCallCount'], 1)
        self.assertIn('firstOutputObservedAt', samples[-1])
        self.assertIn('terminalObservedAt', samples[-1])
        self.assertNotIn('firstTokenMs', samples[-1])
        self.assertNotIn('modelCallCount', samples[-1])

    async def test_model_route_is_snapshot_setting_not_display_name(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {'model':'original'}
        runtime._panel_profile = ContextVar('profile', default={'modelId':'real-model','runtimeModelId':'qqroute_123'})
        self.assertEqual(runtime._runtime_setting('model','fallback'), 'qqroute_123')

    async def test_route_change_starts_fresh_session_and_keeps_old_history(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._panel_profile = ContextVar('profile', default={'modelId':'real-model','runtimeModelId':'qqroute_new','eligibleMachineNames':['server-admin']})
        runtime.store = SimpleNamespace(set_session=Mock(), audit=Mock())
        runtime._select_machine = AsyncMock(return_value={'id':'machine'})
        runtime._apply_session_defaults = AsyncMock()
        chat = {'umo':'one','peer_id':'a','admin_session_id':'old'}
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'active':True,'thinking':False,'model':'qqroute_old'}),create=True), \
             patch.object(runtime_mod.session_ops,'spawn_session',AsyncMock(return_value=(True,'ok','new')),create=True), \
             patch.object(runtime_mod.session_ops,'rename_session',AsyncMock(),create=True), \
             patch.object(runtime_mod.session_ops,'abort_session',AsyncMock(),create=True) as abort:
            self.assertEqual(await runtime._ensure_session(None,chat,'server','/workspace'), 'new')
        abort.assert_not_called()
        runtime._apply_session_defaults.assert_not_called()
        self.assertEqual(chat['admin_session_id'], 'new')

    async def test_route_change_cannot_detach_a_busy_session(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._panel_profile = ContextVar('profile', default={'runtimeModelId':'qqroute_new','eligibleMachineNames':['server-admin']})
        runtime.store = SimpleNamespace(set_session=Mock(), audit=Mock())
        chat = {'umo':'one','peer_id':'a','admin_session_id':'old'}
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'active':True,'thinking':True,'model':'qqroute_old'}),create=True):
            with self.assertRaisesRegex(RuntimeError, '仍在执行'):
                await runtime._ensure_session(None,chat,'server','/workspace')
        runtime.store.set_session.assert_not_called()

    async def test_public_transition_block_does_not_trigger_failure_cleanup_abort(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime.store = SimpleNamespace(set_session=Mock(), audit=Mock())
        runtime._request_gates = {'normal':asyncio.Semaphore(1)}
        runtime._run = AsyncMock(side_effect=runtime_mod.SessionTransitionBlocked('old task still active'))
        runtime._invalidate_session = AsyncMock()
        chat = {'umo':'one','public_session_id':'old'}
        with self.assertRaises(runtime_mod.SessionTransitionBlocked):
            await runtime.run(chat=chat, mode='normal')
        runtime._invalidate_session.assert_not_called()
        runtime.store.set_session.assert_not_called()
        self.assertEqual(chat['public_session_id'], 'old')

    async def test_unconfirmed_profile_blocks_before_sending_user_task(self):
        runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        runtime.config = {'model':'selected','reasoning_effort':'low'}
        runtime.store = SimpleNamespace(audit=Mock())
        runtime._panel_profile = ContextVar('profile',default={'modelId':'selected'})
        runtime.client_for_mode = lambda mode:None
        runtime._workspace = AsyncMock(return_value='/workspace')
        runtime._ensure_session = AsyncMock(return_value='sid')
        runtime._report_progress = AsyncMock()
        clock = iter(range(20))
        runtime._monotonic = lambda:next(clock)
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'model':'wrong','modelReasoningEffort':'low'}),create=True), \
             patch.object(runtime_mod.session_ops,'send_message',AsyncMock(),create=True) as send, \
             patch.object(runtime_mod.asyncio,'sleep',AsyncMock()):
            with self.assertRaisesRegex(runtime_mod.CodexTurnError,'请求未发送'):
                await runtime._run(chat={'umo':'one'},mode='server',prompt='calculate',upload_sources=[])
        send.assert_not_called()

    def test_observations_survive_restart_without_changing_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'bridge.db'
            ledger = ledger_mod.TaskLedger(path, clock=lambda:100)
            task = ledger.create(umo='one', owner='a', title='calculate', mode='normal')
            ledger.observe_runtime(task['id'], 'run-1', {'phase':'preparing','executionStartedAt':100,
                'executionProfile':{'modelId':'real','machineId':'public-id','machineHost':'qq-public','apiKey':'secret'}, 'prompt':'secret'})
            ledger.observe_runtime(task['id'], 'run-1', {'phase':'retrying','retryAttempt':1,'nextRetryAt':130,
                'terminalObservedAt':103,'toolCallCount':0})
            restarted = ledger_mod.TaskLedger(path)
            with restarted.db() as db:
                rows = db.execute('SELECT * FROM task_runtime_observations').fetchall()
            self.assertEqual(len(rows), 1)
            data = json.loads(rows[0]['snapshot'])
            self.assertEqual(data['executionStartedAt'], 100)
            self.assertEqual(data['terminalObservedAt'], 103)
            self.assertEqual(data['retryAttempt'], 1)
            self.assertEqual(data['nextRetryAt'], 130)
            self.assertEqual(data['executionProfile']['machineId'], 'public-id')
            self.assertEqual(data['executionProfile']['machineHost'], 'qq-public')
            self.assertNotIn('secret', json.dumps(data))
            self.assertEqual(restarted.get(task['id'])['status'], 'queued')


if __name__ == '__main__': unittest.main()
