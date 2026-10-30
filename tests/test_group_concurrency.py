"""Exercise real message routing, storage, dispatch and delivery without QQ/network."""
from __future__ import annotations

import ast
import asyncio
import contextvars
import importlib.util
import json
import re
import shutil
import tempfile
import threading
import time
import types
import unittest
import uuid
from unittest.mock import patch
from pathlib import Path

from test_bridge import BridgeStore, ROOT, load_module, runtime_mod


class Plain:
    def __init__(self, text):
        self.text = text


class Reply:
    def __init__(self, id):
        self.id = str(id)


class At:
    def __init__(self, qq):
        self.qq = str(qq)


class Chain:
    def __init__(self, chain=None):
        self.chain = chain or []

    def message(self, text):
        self.chain.append(Plain(text))
        return self


routing = load_module('astrbot_plugin_codex_qq_bridge.event_routing', 'event_routing.py')
wake = load_module('astrbot_plugin_codex_qq_bridge.wake_events', 'wake_events.py')
delivery = load_module('astrbot_plugin_codex_qq_bridge.text_delivery', 'text_delivery.py')
tree = ast.parse((ROOT / 'engine.py').read_text(encoding='utf-8'))
plugin_class = next(n for n in tree.body if isinstance(n, ast.ClassDef))
plugin_class.bases = []
plugin_class.decorator_list = []
for method in plugin_class.body:
    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
        method.decorator_list = [d for d in method.decorator_list if isinstance(d, ast.Name)]
namespace = dict(
    __name__='astrbot_plugin_codex_qq_bridge.main', __package__='astrbot_plugin_codex_qq_bridge',
    asyncio=asyncio, contextvars=contextvars, time=time, uuid=uuid, json=json, re=re, Path=Path, shutil=shutil,
    MessageChain=Chain, Comp=types.SimpleNamespace(At=At, Reply=Reply),
    file_ops=types.SimpleNamespace(extract_files_from_message=lambda e: []),
    session_ops=types.SimpleNamespace(), ADMIN_QQ_DEFAULT='admin',
    logger=types.SimpleNamespace(**{n: lambda *a, **kw: None for n in ('info','warning','error','exception')}),
    sanitise_error=lambda e, *args: str(e),
    MSG_ID_RE=re.compile(r'\s*\[MSG_ID:[^\]]+\]\s*$'), AT_TEXT_RE=re.compile(r'\[At:\d+\]'),
    prepare_text_delivery=delivery.prepare_text_delivery,
)
group_module = load_module('astrbot_plugin_codex_qq_bridge.group_inbox', 'group_inbox.py')
state_module = load_module('astrbot_plugin_codex_qq_bridge.conversation_state', 'conversation_state.py')
namespace['ConversationState'] = state_module.ConversationState
chat_commands = load_module('astrbot_plugin_codex_qq_bridge.chat_commands', 'chat_commands.py')
namespace.update(parse_chat_command=chat_commands.parse_chat_command, render_chat_command=chat_commands.render_chat_command)
contract_module = load_module('astrbot_plugin_codex_qq_bridge.reply_contract','reply_contract.py')
namespace.update(StoredEvent=contract_module.StoredEvent,ReceiptEvent=contract_module.ReceiptEvent,reply_kind=contract_module.reply_kind,unrelated_clock_reply=contract_module.unrelated_clock_reply)
namespace.update(GroupInbox=group_module.GroupInbox, GROUP_INSTRUCTION=group_module.GROUP_INSTRUCTION,
                 GROUP_TOOLS=group_module.GROUP_TOOLS, CodexBridgeRuntime=runtime_mod.CodexBridgeRuntime)
for name in ('resolve_group_id', 'should_dispatch', 'should_block_unmentioned_group'):
    namespace[name] = getattr(routing, name)
for name in ('is_system_wake_event', 'direct_reminder_message', 'should_accept_sender'):
    namespace[name] = getattr(wake, name)
if (ROOT / 'turn_queue.py').exists():
    queue_module = load_module('astrbot_plugin_codex_qq_bridge.turn_queue', 'turn_queue.py')
    namespace.update(TurnQueue=queue_module.TurnQueue, QueueRejected=queue_module.QueueRejected)
exec(compile(ast.fix_missing_locations(ast.Module(body=[plugin_class], type_ignores=[])), str(ROOT / 'engine.py'), 'exec'), namespace)
Plugin = namespace[plugin_class.name]


class Event:
    def __init__(self, number, sender=None, group='123', text=None):
        self.message_str = text or f'question-{number}'
        self.sender = sender or f'user-{number}'
        self.group = group
        self.unified_msg_origin = f'qq:GroupMessage:{group}'
        self.message_obj = types.SimpleNamespace(message_id=str(number), group_id=group, message=[At('999')], raw_message={})
        self.sent = []
        self.stopped = False

    def get_sender_id(self): return self.sender
    def get_sender_name(self): return self.sender
    def get_self_id(self): return '999'
    def get_group_id(self): return self.group
    def get_session_id(self): return self.group
    def get_messages(self): return self.message_obj.message
    def stop_event(self): self.stopped = True
    async def send(self, chain): self.sent.append(chain)


class GroupConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = self.plugin = object.__new__(Plugin)
        p.config = {'server_admin_qq':'admin', 'queue_wait_timeout': 30, 'group_live_inbox':False}
        p.store = BridgeStore(str(Path(self.tmp.name) / 'bridge.db'))
        p.ATTACHMENT_DIR = Path(self.tmp.name)/'persist'
        p._active_events, p._active_runs, p._locks, p._pending_interactions = {}, {}, {}, {}
        p._request_tasks = set()
        p._ingest_lock = asyncio.Lock()
        p._public_gate = asyncio.Semaphore(1)
        p._current_umo = contextvars.ContextVar('umo', default='')
        p._current_sender = contextvars.ContextVar('sender', default='')
        p._load_persona = lambda: ''
        if 'TurnQueue' in namespace:
            p._turn_queue = namespace['TurnQueue'](p.config)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.calls = []
        self.active, self.max_active = 0, 0
        async def run(**kw):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append(kw)
            self.entered.set()
            try:
                await self.release.wait()
                chat = kw['chat']
                sid = chat.get('public_session_id') or f'session-{len(self.calls)}'
                p.store.set_session(chat['umo'], 'normal', sid)
                chat['public_session_id'] = sid
                return runtime_mod.BridgeResult(text=p._current_sender.get(), session_id=sid,terminal=True)
            finally:
                self.active -= 1
        async def archive(*args): return True, 'ok'
        namespace['session_ops'].archive_session = archive
        p.runtime = types.SimpleNamespace(run=run, client_for_mode=lambda _: None)
        self.tasks = []

    def submit(self, event):
        task = asyncio.create_task(self.plugin.bridge_all_messages(event))
        self.tasks.append(task)
        return task

    async def drain(self):
        self.release.set()
        await asyncio.wait_for(asyncio.gather(*self.tasks), 15)

    async def ingested(self, count):
        async def wait():
            while sum(t.done() for t in self.tasks) + self.plugin._turn_queue.total < count:
                await asyncio.sleep(.01)
        await asyncio.wait_for(wait(), 10)

    async def asyncTearDown(self):
        for task in self.tasks:
            if not task.done(): task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def test_queued_messages_use_current_session(self):
        for i in range(3): self.submit(Event(i))
        await self.entered.wait()
        await self.ingested(3)
        await self.drain()
        self.assertEqual([c['chat']['public_session_id'] for c in self.calls], ['session-1'] * 3)
        self.assertEqual(self.max_active, 1)

    async def test_prompt_excludes_messages_that_arrived_after_request(self):
        await self.plugin._public_gate.acquire()
        for i in range(3): self.submit(Event(i))
        await self.ingested(3)
        self.plugin._public_gate.release()
        await self.drain()
        for i, call in enumerate(self.calls):
            self.assertIn(f'question-{i}', call['prompt'])
            for later in range(i + 1, 3):
                self.assertNotIn(f'question-{later}', call['prompt'])

    async def test_redelivered_message_runs_only_once(self):
        for _ in range(3): self.submit(Event(1))
        await self.entered.wait()
        await self.drain()
        self.assertEqual(len(self.calls), 1)

    async def test_replies_quote_exact_origin(self):
        events = [Event(i) for i in range(3)]
        for e in events: self.submit(e)
        await self.entered.wait()
        await self.ingested(3)
        await self.drain()
        for event in events:
            final = [m for m in event.sent if any(getattr(c,'text',None) == event.sender for c in m.chain)]
            self.assertEqual(len(final), 1)
            self.assertEqual(getattr(final[0].chain[0], 'id', None), event.message_obj.message_id)

    async def test_other_sender_cannot_answer_pending_question(self):
        future = asyncio.get_running_loop().create_future()
        self.plugin._pending_interactions['qq:GroupMessage:123'] = {'sender_id':'owner','future':future}
        self.submit(Event(1, sender='someone-else'))
        await asyncio.sleep(0)
        self.assertFalse(future.done())
        await self.drain()
        self.assertEqual(len(self.calls), 1)

    async def test_fifty_simultaneous_senders_are_bounded_and_keep_fifo(self):
        events = [Event(i) for i in range(50)]
        for e in events: self.submit(e)
        await self.entered.wait()
        await self.ingested(50)
        self.assertEqual(self.plugin._turn_queue.total, 9)
        await self.drain()
        self.assertEqual(len(self.calls), 9)
        self.assertEqual(self.max_active, 1)
        self.assertEqual([c['chat']['_message_row_id'] for c in self.calls], list(range(1,10)))
        self.assertTrue(all(any('队列已满' in getattr(c,'text','') for m in e.sent for c in m.chain) for e in events[9:]))
        self.assertEqual(self.plugin._turn_queue.total, 0)
        self.assertFalse(self.plugin._turn_queue.windows)
        self.assertFalse(self.plugin._active_events)
        self.assertFalse(self.plugin._request_tasks)

    async def test_one_sender_cannot_fill_group_queue(self):
        for i in range(20): self.submit(Event(i, sender='noisy'))
        self.submit(Event(21, sender='quiet'))
        await self.entered.wait()
        await self.ingested(21)
        await self.drain()
        self.assertEqual(len(self.calls), 3)
        self.assertIn('当前发送者QQ：quiet', self.calls[-1]['prompt'])

    async def test_cancelled_waiter_releases_capacity_without_unlocking_active_turn(self):
        first = self.submit(Event(1))
        await self.entered.wait()
        second = self.submit(Event(2))
        await asyncio.sleep(0)
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        self.tasks.remove(second)
        self.assertEqual(self.plugin._turn_queue.total, 1)
        self.submit(Event(3))
        await self.drain()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.max_active, 1)

    async def test_no_queue_ack_and_internal_order_is_preserved(self):
        self.submit(Event(1))
        await self.entered.wait()
        ack = asyncio.Event()
        second = Event(2)
        send = second.send
        async def delayed(chain):
            if any('已排队' in getattr(c,'text','') for c in chain.chain):
                await ack.wait()
            await send(chain)
        second.send = delayed
        self.submit(second)
        self.submit(Event(3))
        await self.ingested(3)
        self.release.set()
        await self.tasks[0]
        await asyncio.sleep(.02)
        self.assertFalse(any('已排队' in getattr(c,'text','') for m in second.sent for c in m.chain))
        ack.set()
        await self.drain()
        self.assertEqual([c['chat']['_message_row_id'] for c in self.calls],[1,2,3])

    async def test_waiting_request_expires_without_model_execution(self):
        self.plugin._turn_queue.wait_timeout = .03
        self.submit(Event(1))
        await self.entered.wait()
        second = Event(2)
        await self.submit(second)
        self.assertTrue(any('等待超时' in getattr(c,'text','') for m in second.sent for c in m.chain))
        await self.drain()
        self.assertEqual(len(self.calls), 1)

    async def test_two_failures_stop_backlog_then_recover(self):
        calls = []
        async def broken(**kw):
            calls.append(kw)
            raise RuntimeError('provider down')
        self.plugin.runtime.run = broken
        for i in range(5): self.submit(Event(i))
        await self.drain()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.plugin._turn_queue.total, 0)
        with patch.object(queue_module.time, 'monotonic', return_value=time.monotonic()+61):
            # Recovery admission is checked without replaying failed requests.
            ticket = self.plugin._turn_queue.reserve('qq:GroupMessage:123','new-user',group=True)
            self.plugin._turn_queue.release(ticket)

    async def test_send_failure_does_not_block_next_sender(self):
        first = Event(1)
        async def fail(chain): raise RuntimeError('QQ disconnected')
        first.send = fail
        self.submit(first)
        self.submit(Event(2))
        await self.entered.wait()
        await self.drain()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.plugin._turn_queue.total, 0)

    async def test_cancel_during_archive_releases_token_and_capacity(self):
        archiving = asyncio.Event()
        async def archive(*args):
            archiving.set()
            await asyncio.Event().wait()
        namespace['session_ops'].archive_session = archive
        task = self.submit(Event(1))
        self.release.set()
        await archiving.wait()
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        self.assertFalse(self.plugin._active_events)
        self.assertFalse(self.plugin._public_gate.locked())
        self.assertEqual(self.plugin._turn_queue.total,0)
        with self.plugin.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM context_tokens').fetchone()[0],0)

    async def test_reset_waits_for_active_turn(self):
        self.plugin.config['private_live_inbox']=False
        first=Event(1,sender='alice',group='')
        first.unified_msg_origin='qq:FriendMessage:alice'
        first.get_session_id=lambda:'alice'
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(),2)
        event=Event(2,sender='alice',group='',text='/codex reset')
        event.unified_msg_origin=first.unified_msg_origin
        event.get_session_id=lambda:'alice'
        reset = self.submit(event)
        await asyncio.sleep(0)
        self.assertFalse(reset.done())
        namespace['session_ops'].abort_session = namespace['session_ops'].archive_session
        await self.drain()
        self.assertIsNone(self.plugin.store.get_chat(first.unified_msg_origin)['public_session_id'])

    async def test_slow_message_storage_does_not_block_event_loop(self):
        record = self.plugin._record_incoming
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def slow(*args):
            started.set()
            release.wait(1)
            finished.set()
            return record(*args)
        self.plugin._record_incoming = slow
        self.submit(Event(1))
        self.assertTrue(await asyncio.to_thread(started.wait, 1))
        self.assertFalse(finished.is_set(), 'event loop was blocked until storage returned')
        release.set()
        await self.drain()


class ScopedSnapshotTests(unittest.TestCase):
    def test_token_snapshot_and_dedup_survive_store_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'bridge.db')
            s = BridgeStore(path)
            s.ensure_chat('g','group','123')
            def add(mid):
                return s.add_message(umo='g',message_id=mid,sender_id='u',sender_name='u',sent_at=1,text=mid,attachments=[{'name':mid,'kind':'url','url':'https://example.test/x'}])
            first = add('first')
            token = s.issue_context_token('g',max_message_row_id=first)
            add('later')
            self.assertTrue(s.claim_request(first))
            s = BridgeStore(path)
            self.assertFalse(s.claim_request(first))
            scope = s.context_token_scope(token)
            cutoff = scope['max_message_row_id']
            self.assertEqual([m['text'] for m in s.recent_messages('g', max_message_row_id=cutoff)], ['first'])
            self.assertIsNone(s.message_detail('g','later',max_message_row_id=cutoff))
            later_attachment = s.message_detail('g','later')['attachments'][0]['id']
            self.assertIsNone(s.attachment_source('g',later_attachment,max_message_row_id=cutoff))
            s.revoke_context_token(token)
            self.assertIsNone(s.context_token_scope(token))


if __name__ == '__main__':
    unittest.main()
