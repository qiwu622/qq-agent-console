"""Exercise the full QQ prompt and real runtime dispatch with synthetic HAPI IO."""
import asyncio
from contextvars import ContextVar
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_bridge import BridgeStore, CodexBridgeRuntime, runtime_mod
from test_group_concurrency import Plugin


def build_prompt(store, *, mode='server', text='你是什么模型？'):
    chat = store.ensure_chat('identity:' + mode, 'private', 'synthetic-peer')
    store.add_message(umo=chat['umo'], message_id='m1', sender_id='synthetic-user', sender_name='synthetic',
                      sent_at=1, text=text, attachments=[])
    chat['_group_inbox'] = SimpleNamespace(items={'m1': {'text': text}}, pending=lambda:[{'text':text}])
    plugin = Plugin.__new__(Plugin)
    plugin.config, plugin.store = {}, store
    plugin._load_persona = lambda: ''
    inbox = json.dumps({'revision': 1, 'messages': [{'message_id': 'm1', 'sender_id': 'synthetic-user',
        'text': text, 'task_id': 'synthetic-task', 'status': 'running', 'has_attachments': False}],
        'reply_now': False}, ensure_ascii=False)
    return chat, plugin._build_prompt(chat, 'synthetic-user', inbox, 'synthetic-context-token', mode)


class FullPromptIdentityTests(unittest.TestCase):
    def test_desktop_choices_use_current_capabilities_and_preserve_existing_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            _, prompt = build_prompt(BridgeStore(str(Path(folder) / 'bridge.db')))
        self.assertNotIn('Codex 模型只允许 gpt-5.6-sol', prompt)
        self.assertNotIn('gpt-5.6-sol 和 max', prompt)
        self.assertIn('工具返回的可用模型', prompt)
        self.assertIn('保留当前设置', prompt)
        self.assertIn('新桌面任务和服务器会话都不得绕过审批', prompt)
        self.assertIn('【本轮收件箱】', prompt)


def profile(model='gpt-6-astra', *, provider='official-admin', effort='high', version=4, route='a'):
    return dict(modelId=model, providerId=provider, harnessId='codex', reasoningEffort=effort,
                version=version, runtimeModelId='qqroute_' + route * 32)


def event(seq, kind, **values):
    return {'seq': seq, 'content': {'role': 'agent', 'content': {
        'type': 'event' if kind == 'ready' else 'codex', 'data': {'type': kind, **values}}}}


class SyntheticHapi:
    """Mock transport only: real runtime creates, confirms, submits and polls sessions."""
    def __init__(self):
        self.sessions, self.history, self.sent = {}, {}, []
        self.after_detail = None
        self.fail_first = False

    async def fetch_machines(self, client):
        host = 'server-admin' if client.scope == 'admin' else 'qq-public'
        return [{'id': client.scope + '-machine', 'metadata': {'host': host}}]

    async def spawn_session(self, client, machine, workspace, harness, **options):
        sid = f'{client.scope}-{len(self.sessions)}'
        host = 'server-admin' if client.scope == 'admin' else 'qq-public'
        self.sessions[sid] = dict(active=True, thinking=False, model=options['model'],
            modelReasoningEffort=options['model_reasoning_effort'],
            metadata={'host': host, 'machineId': machine})
        self.history[sid] = []
        return True, 'ok', sid

    async def fetch_session_detail(self, client, sid):
        if self.after_detail:
            self.after_detail()
        return dict(self.sessions[sid])

    async def fetch_messages(self, client, sid, **options):
        return list(self.history[sid])

    async def send_message(self, client, sid, prompt, attachments, **options):
        self.sent.append(dict(scope=client.scope, sid=sid, prompt=prompt))
        start = len(self.history[sid]) + 1
        failed = self.fail_first and len(self.sent) == 1
        text = 'Task failed: upstream 503 Service Unavailable' if failed else 'synthetic-result'
        message = event(start, 'message', message=text)
        if failed:
            message['content']['content']['type'] = 'event'
        self.history[sid] += [message, event(start + 1, 'ready')]
        return True, 'accepted'

    def patch(self, stack):
        for name in ('fetch_machines', 'spawn_session', 'fetch_session_detail', 'fetch_messages', 'send_message'):
            stack.enter_context(patch.object(runtime_mod.session_ops, name, getattr(self, name), create=True))
        stack.enter_context(patch.object(runtime_mod.session_ops, 'rename_session', AsyncMock(), create=True))


class RuntimeIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.profiles_path = root / 'admin-panel' / 'runtime-profiles.json'
        self.profiles_path.parent.mkdir()
        self.document = {'providerRelayEnabled': True,
            'providerRelayMachines': {'admin': ['server-admin'], 'public': ['qq-public']},
            'profiles': {'admin': profile(), 'public': profile('public-model', provider='public-provider',
                                                           effort='medium', version=8, route='b')}}
        self.save_profiles()
        self.runtime = CodexBridgeRuntime.__new__(CodexBridgeRuntime)
        self.runtime.config = {'model': 'unconfirmed-config-default', 'reasoning_effort': 'low'}
        self.runtime.store = BridgeStore(str(root / 'bridge.db'))
        self.runtime._panel_profile = ContextVar('test_profile', default={})
        self.runtime._request_gates = {'admin': asyncio.Semaphore(1), 'normal': asyncio.Semaphore(1)}
        self.runtime.admin_client = SimpleNamespace(scope='admin')
        self.runtime.public_client = SimpleNamespace(scope='public')
        self.runtime.progress_callback = self.runtime.run_context_callback = self.runtime.observation_callback = None
        self.runtime._workspace = AsyncMock(return_value='/synthetic/workspace')
        self.hapi = SyntheticHapi()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.hapi.patch(self.stack)

    def save_profiles(self):
        self.profiles_path.write_text(json.dumps(self.document), encoding='utf-8')

    async def run_prompt(self, mode='server', text='你是什么模型？'):
        chat, prompt = build_prompt(self.runtime.store, mode=mode, text=text)
        result = await self.runtime.run(chat=chat, mode=mode, prompt=prompt, upload_sources=[])
        self.assertTrue(result.terminal)
        self.assertEqual(result.text, 'synthetic-result')
        return next(item['prompt'] for item in reversed(self.hapi.sent)
                    if item['scope'] == ('admin' if mode == 'server' else 'public'))

    def metadata(self, prompt):
        marker = '【本轮已确认的执行配置】\n'
        self.assertEqual(prompt.count(marker), 1)
        return json.loads(prompt.split(marker, 1)[1].split('\n', 1)[0])

    async def test_real_dispatch_receives_confirmed_display_identity_not_backend_alias(self):
        prompt = await self.run_prompt()
        self.assertEqual(self.metadata(prompt), dict(modelId='gpt-6-astra', providerId='official-admin',
            harnessId='codex', reasoningEffort='high', profileVersion=4, scope='admin'))
        self.assertIn('【本轮收件箱】', prompt)
        self.assertIn('你是什么模型？', prompt)
        self.assertNotIn('qqroute_', prompt)
        self.assertNotIn('unconfirmed-config-default', prompt)
        self.assertIn('不必读取文档或技能', prompt)
        self.assertIn('仍按需查阅官方文档', prompt)

    async def test_profile_change_during_confirmation_keeps_turn_snapshot_and_next_turn_updates(self):
        def change_profile():
            self.document['profiles']['admin'] = profile('next-model', provider='next-provider',
                                                       effort='medium', version=5, route='c')
            self.save_profiles()
            self.hapi.after_detail = None
        self.hapi.after_detail = change_profile
        first = self.metadata(await self.run_prompt())
        second = self.metadata(await self.run_prompt(text='现在的模型和思考强度呢？'))
        self.assertEqual((first['modelId'], first['profileVersion'], first['reasoningEffort']),
                         ('gpt-6-astra', 4, 'high'))
        self.assertEqual((second['modelId'], second['profileVersion'], second['reasoningEffort']),
                         ('next-model', 5, 'medium'))
        self.assertEqual(second['providerId'], 'next-provider')
        self.assertNotEqual(self.hapi.sent[0]['sid'], self.hapi.sent[1]['sid'])
        acknowledged = json.loads((self.profiles_path.parent / 'applied-admin.json').read_text())
        self.assertEqual(acknowledged['profileVersion'], 5)

    async def test_concurrent_admin_and_public_runs_cannot_share_identity(self):
        admin, public = await asyncio.gather(self.run_prompt('server'), self.run_prompt('normal'))
        self.assertEqual(self.metadata(admin)['scope'], 'admin')
        self.assertEqual(self.metadata(public), dict(modelId='public-model', providerId='public-provider',
            harnessId='codex', reasoningEffort='medium', profileVersion=8, scope='public'))
        self.assertNotIn('public-model', admin)
        self.assertNotIn('gpt-6-astra', public)
        self.assertNotIn('official-admin', public)
        self.assertNotIn('qqroute_', public)
        self.assertEqual(self.runtime._panel_profile.get(), {})

    async def test_missing_profile_does_not_present_config_fallback_as_confirmed_identity(self):
        self.profiles_path.unlink()
        prompt = await self.run_prompt()
        self.assertNotIn('【本轮已确认的执行配置】', prompt)
        self.assertNotIn('unconfirmed-config-default', prompt)
        self.assertNotIn('gpt-6-astra', prompt)
        self.assertFalse((self.profiles_path.parent / 'applied-admin.json').exists())

    async def test_unknown_display_fields_never_turn_route_alias_into_model_name(self):
        selected = self.document['profiles']['admin']
        selected['modelId'] = selected['runtimeModelId']
        selected.pop('providerId')
        self.save_profiles()
        prompt = await self.run_prompt()
        identity = self.metadata(prompt)
        self.assertNotIn('modelId', identity)
        self.assertNotIn('providerId', identity)
        self.assertNotIn('qqroute_', prompt)
        self.assertIn('未给出的属性应说明未知', prompt)

    async def test_unconfirmed_executor_never_receives_identity_or_user_request(self):
        def wrong_executor():
            for detail in self.hapi.sessions.values():
                detail['model'] = 'different-route'
        self.hapi.after_detail = wrong_executor
        clock = iter(range(100))
        self.runtime._monotonic = lambda: next(clock)
        with patch.object(runtime_mod.asyncio, 'sleep', AsyncMock()):
            with self.assertRaisesRegex(runtime_mod.CodexTurnError, '请求未发送'):
                await self.run_prompt()
        self.assertEqual(self.hapi.sent, [])
        self.assertFalse((self.profiles_path.parent / 'applied-admin.json').exists())

    async def test_retry_has_one_fresh_identity_block_and_preserves_full_original_goal(self):
        self.hapi.fail_first = True
        with patch.object(runtime_mod.asyncio, 'sleep', AsyncMock()):
            prompt = await self.run_prompt(text='继续说明当前模型和思考强度')
        self.assertEqual(len(self.hapi.sent), 2)
        for sent in self.hapi.sent:
            self.assertEqual(self.metadata(sent['prompt'])['modelId'], 'gpt-6-astra')
            self.assertIn('继续说明当前模型和思考强度', sent['prompt'])
        self.assertEqual(self.hapi.sent[0]['prompt'], prompt)


if __name__ == '__main__':
    unittest.main()
