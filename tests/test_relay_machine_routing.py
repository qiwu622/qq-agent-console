"""Relay profiles must reach the configured worker, not a legacy PC runner."""
import json
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_bridge import CodexBridgeRuntime, runtime_mod


ROUTE = 'qqroute_' + '1' * 32
MACHINES = [
    {'id': 'pc-id', 'metadata': {'host': 'qq-pc', 'homeDir': '/home/qqcodex'}},
    {'id': 'public-id', 'metadata': {'host': 'qq-public', 'homeDir': '/home/qqcodex'}},
    {'id': 'admin-id', 'metadata': {'host': 'server-admin', 'homeDir': '/root'}},
]


def profile(**extra):
    return dict(harnessId='codex', providerId='relay', modelId='real-model',
                runtimeModelId=ROUTE, reasoningEffort='low', version=1, **extra)


def session(host='qq-public', machine='public-id', **extra):
    return dict(active=True, thinking=False, model=ROUTE, modelReasoningEffort='low',
                metadata={'host': host, 'machineId': machine}, **extra)


def runtime(scope='public'):
    value = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
    value.config = {'pc_machine_name': 'qq-pc', 'public_machine_name': 'qq-public',
                    'admin_machine_name': 'server-admin'}
    value._panel_profile = ContextVar('relay-profile', default=profile(
        eligibleMachineNames=['qq-public' if scope == 'public' else 'server-admin']))
    value.store = SimpleNamespace(set_session=Mock(), audit=Mock(), path='unused-test.db')
    return value


class RelayProfilePolicy(unittest.TestCase):
    def read(self, document, mode='normal'):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'admin-panel').mkdir()
            (root / 'admin-panel/runtime-profiles.json').write_text(json.dumps(document))
            return runtime_mod.read_profile(root / 'bridge.db', mode)

    def document(self, **extra):
        return dict(providerRelayEnabled=True, profiles={'public': profile(), 'admin': profile()}, **extra)

    def test_default_workers_are_scope_specific(self):
        self.assertEqual(self.read(self.document())['eligibleMachineNames'], ['qq-public'])
        self.assertEqual(self.read(self.document(), 'server')['eligibleMachineNames'], ['server-admin'])

    def test_only_document_policy_can_supply_machine_names(self):
        document = self.document(providerRelayMachines={'public': ['other-relay'], 'admin': ['admin-relay']})
        document['profiles']['public']['eligibleMachineNames'] = ['qq-pc']
        self.assertEqual(self.read(document)['eligibleMachineNames'], ['other-relay'])

    def test_explicit_invalid_policy_never_falls_back(self):
        for policy in (None, {}, {'admin': ['server-admin']}, {'public': []},
                       {'public': 'qq-public'}, {'public': ['']}, {'public': [False]}):
            with self.subTest(policy=policy), self.assertRaisesRegex(RuntimeError, '运行器'):
                self.read(self.document(providerRelayMachines=policy))

    def test_pc_admin_retains_its_separate_authorized_path(self):
        self.assertEqual(self.read(self.document(providerRelayMachines={}), 'pc_admin'), {})

    def test_ack_copies_only_confirmed_machine_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root/'admin-panel').mkdir()
            detail = session(); detail['metadata']['apiKey'] = 'must-not-copy'
            runtime_mod.acknowledge_profile(root/'bridge.db', 'normal', profile(), 'sid', session_detail=detail)
            data = json.loads((root/'admin-panel/applied-public.json').read_text())
            self.assertEqual(data['machineId'], 'public-id')
            self.assertEqual(data['machineHost'], 'qq-public')
            self.assertNotIn('must-not-copy', json.dumps(data))


class RelayMachineRouting(unittest.IsolatedAsyncioTestCase):
    async def test_both_workers_online_selects_relay_without_changing_pc_identity(self):
        value = runtime()
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True):
            self.assertEqual((await value._select_machine(None, 'normal'))['id'], 'public-id')
        self.assertEqual(value.config['pc_machine_name'], 'qq-pc')

    async def test_no_eligible_worker_refuses_pc_and_root_fallbacks(self):
        for scope, mode, machines in [('public', 'normal', MACHINES[:1]),
                                      ('admin', 'server', [{'id': 'other', 'metadata': {'host': 'unknown-root', 'homeDir': '/root'}}])]:
            with self.subTest(scope=scope), patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=machines), create=True):
                with self.assertRaisesRegex(RuntimeError, '找不到'):
                    await runtime(scope)._select_machine(None, mode)

    async def test_same_route_on_old_pc_session_starts_new_relay_session(self):
        value = runtime()
        value._apply_session_defaults = AsyncMock()
        chat = {'umo': 'group', 'peer_id': '1', 'public_session_id': 'old-pc'}
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=session('qq-pc', 'pc-id')), create=True), \
             patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(return_value=(True, 'ok', 'new-relay')), create=True) as spawn, \
             patch.object(runtime_mod.session_ops, 'rename_session', AsyncMock(), create=True), \
             patch.object(runtime_mod.session_ops, 'abort_session', AsyncMock(), create=True) as abort:
            self.assertEqual(await value._ensure_session(None, chat, 'normal', '/workspace'), 'new-relay')
        self.assertEqual(spawn.call_args.args[1], 'public-id')
        abort.assert_not_called()
        value._apply_session_defaults.assert_not_called()
        self.assertEqual(chat['public_session_id'], 'new-relay')

    async def test_busy_or_unknown_old_turn_is_left_intact(self):
        for thinking in (True, None):
            value = runtime()
            chat = {'umo': 'group', 'peer_id': '1', 'public_session_id': 'old-pc'}
            detail = session('qq-pc', 'pc-id'); detail['thinking'] = thinking
            with self.subTest(thinking=thinking), \
                 patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
                 patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=detail), create=True), \
                 patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(), create=True) as spawn:
                with self.assertRaises(runtime_mod.SessionTransitionBlocked):
                    await value._ensure_session(None, chat, 'normal', '/workspace')
            value.store.set_session.assert_not_called()
            spawn.assert_not_called()
            self.assertEqual(chat['public_session_id'], 'old-pc')

    async def test_eligible_idle_session_is_reused_without_spawning(self):
        value = runtime()
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=session()), create=True), \
             patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(), create=True) as spawn:
            self.assertEqual(await value._ensure_session(None, {'public_session_id': 'good'}, 'normal', '/workspace'), 'good')
        spawn.assert_not_called()

    async def test_eligible_but_busy_session_cannot_accept_another_request(self):
        value = runtime()
        detail = session(); detail['thinking'] = True
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=detail), create=True):
            with self.assertRaises(runtime_mod.SessionTransitionBlocked):
                await value._ensure_session(None, {'public_session_id': 'busy'}, 'normal', '/workspace')
        value.store.set_session.assert_not_called()

    async def test_resume_cannot_migrate_a_valid_session_to_pc(self):
        value = runtime()
        value._apply_session_defaults = AsyncMock()
        inactive = session(); inactive['active'] = False
        chat = {'public_session_id': 'old-relay'}
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(side_effect=[inactive, session('qq-pc', 'pc-id')]), create=True), \
             patch.object(runtime_mod.session_ops, 'resume_session', AsyncMock(return_value=(True, 'ok', 'wrong-resume')), create=True), \
             patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(), create=True) as spawn:
            with self.assertRaises(runtime_mod.SessionTransitionBlocked):
                await value._ensure_session(None, chat, 'normal', '/workspace')
        self.assertEqual(chat['public_session_id'], 'old-relay')
        value.store.set_session.assert_not_called()
        value._apply_session_defaults.assert_not_called()
        spawn.assert_not_called()

    async def test_resume_with_confirmed_defaults_skips_two_setting_writes(self):
        value = runtime()
        value._apply_session_defaults = AsyncMock()
        inactive = session(); inactive['active'] = False
        chat = {'umo': 'chat', 'public_session_id': 'old-relay'}
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(side_effect=[inactive, session()]), create=True), \
             patch.object(runtime_mod.session_ops, 'resume_session', AsyncMock(return_value=(True, 'ok', 'resumed')), create=True):
            self.assertEqual(await value._ensure_session(None, chat, 'normal', '/workspace'), 'resumed')
        value._apply_session_defaults.assert_not_awaited()

    async def test_resume_with_changed_effort_still_applies_settings(self):
        value = runtime()
        value._apply_session_defaults = AsyncMock()
        inactive = session(); inactive['active'] = False
        resumed = session(); resumed['modelReasoningEffort'] = 'high'
        chat = {'umo': 'chat', 'public_session_id': 'old-relay'}
        with patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(side_effect=[inactive, resumed]), create=True), \
             patch.object(runtime_mod.session_ops, 'resume_session', AsyncMock(return_value=(True, 'ok', 'resumed')), create=True):
            self.assertEqual(await value._ensure_session(None, chat, 'normal', '/workspace'), 'resumed')
        value._apply_session_defaults.assert_awaited_once_with(None, 'resumed')

    async def test_relay_spawn_uses_server_tool_endpoint_in_real_run(self):
        for server_endpoint in ('unix:///run/qq-context/context.sock', 'http://172.21.0.1:6192'):
            value = runtime()
            value.config.update(context_server_endpoint=server_endpoint, context_pc_endpoint='http://127.0.0.1:36190')
            value.client_for_mode = lambda mode: None
            value._workspace = AsyncMock(return_value='/workspace')
            value._report_progress = AsyncMock()
            value._publish_run_context = AsyncMock()
            value._upload_sources = AsyncMock(return_value=[])
            value._wait_for_final = AsyncMock(return_value='done')
            with self.subTest(endpoint=server_endpoint), \
                 patch.object(runtime_mod, 'acknowledge_profile', Mock()), \
                 patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
                 patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=session()), create=True) as detail_calls, \
                 patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(return_value=(True, 'ok', 'relay')), create=True) as spawn, \
                 patch.object(runtime_mod.session_ops, 'rename_session', AsyncMock(), create=True), \
                 patch.object(runtime_mod.session_ops, 'fetch_messages', AsyncMock(return_value=[]), create=True), \
                 patch.object(runtime_mod.session_ops, 'send_message', AsyncMock(return_value=(True, 'ok')), create=True) as send:
                await value._run(chat={'umo': 'group', 'peer_id': '1'}, mode='normal',
                                 prompt='tool endpoint: @@QQ_CONTEXT_ENDPOINT@@', upload_sources=[])
            self.assertEqual(spawn.call_args.args[1], 'public-id')
            self.assertTrue(send.call_args.args[2].endswith('tool endpoint: ' + server_endpoint))
            self.assertEqual(send.call_args.args[2].count('【本轮已确认的执行配置】'), 1)
            self.assertNotIn('@@QQ_CONTEXT_ENDPOINT@@', send.call_args.args[2])
            self.assertNotIn('127.0.0.1:36190', send.call_args.args[2])
            self.assertEqual(value.config['pc_machine_name'], 'qq-pc')
            # Endpoint selection reuses this turn's confirmed identity snapshot.
            self.assertEqual(detail_calls.await_count, 1)

    async def test_matching_alias_on_wrong_machine_cannot_be_confirmed_or_submitted(self):
        for detail in (session('qq-pc', 'pc-id'), session('qq-public', 'pc-id'),
                       session('qq-public', ''), session('', 'public-id')):
            value = runtime()
            value.client_for_mode = lambda mode: None
            value._workspace = AsyncMock(return_value='/workspace')
            value._ensure_session = AsyncMock(return_value='untrusted')
            value._report_progress = AsyncMock()
            value._publish_run_context = AsyncMock()
            value._upload_sources = AsyncMock(return_value=[])
            value._wait_for_final = AsyncMock(return_value='done')
            ticks = iter(range(20)); value._monotonic = lambda: next(ticks)
            with self.subTest(detail=detail), \
                 patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES), create=True), \
                 patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=detail), create=True), \
                 patch.object(runtime_mod, 'acknowledge_profile', Mock()), \
                 patch.object(runtime_mod.session_ops, 'fetch_messages', AsyncMock(return_value=[]), create=True), \
                 patch.object(runtime_mod.session_ops, 'send_message', AsyncMock(return_value=(True, 'ok')), create=True) as send, \
                 patch.object(runtime_mod.asyncio, 'sleep', AsyncMock()):
                with self.assertRaisesRegex(runtime_mod.CodexTurnError, '请求未发送'):
                    await value._run(chat={'umo': 'group'}, mode='normal', prompt='task', upload_sources=[])
            send.assert_not_called()


if __name__ == '__main__': unittest.main()
