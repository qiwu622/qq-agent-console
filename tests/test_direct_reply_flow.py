"""A one-result path still goes through real inbox/receipt/terminal handling."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock

import test_group_concurrency as base


class DirectReplyFlow(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    async def test_resumed_task_records_latest_error_without_automatic_chat_notices(self):
        self.plugin.config['group_live_inbox'] = True
        self.plugin._resume_preflight = AsyncMock(return_value=True)
        self.plugin.runtime.run = AsyncMock(side_effect=[RuntimeError('payload truncated'), RuntimeError('session unavailable')])
        first = base.Event(1, sender='alice', text='处理这份工作')
        self.submit(first); await self.drain()
        state = self.plugin._conversation_state()
        original = state.list(first.unified_msg_origin, include_conversations=True)[0]
        # A restored goal can be present in a later internal batch with the same
        # origin row. Its second failure has a different cause, as in production.
        row_id = self.plugin.store.recent_messages(first.unified_msg_origin)[0]['id']
        state.mark(row_id, 'queued')
        self.tasks.append(asyncio.create_task(self.plugin._accept_group_message(first, row_id, first.message_str, [])))
        await self.drain()
        current = state.get(original['id'])
        self.assertEqual(current['status'], 'blocked')
        self.assertIn('session unavailable', current['error'])
        self.assertNotIn('reply_id', current['error'])
        with state.db() as db:
            rows = db.execute('SELECT state FROM qq_reply_outbox WHERE task_id=?',(original['id'],)).fetchall()
        self.assertEqual(len(rows), 0)
        self.assertEqual(first.sent, [])

    async def assert_empty_result_is_quiet(self, private):
        self.plugin.config['group_live_inbox'] = True
        self.plugin.config['private_live_inbox'] = True
        event = base.Event(1, sender='admin' if private else 'alice',
                           group='' if private else '123', text='整理这份工作资料')
        if private:
            event.unified_msg_origin = 'qq:FriendMessage:admin'
            event.get_session_id = lambda: 'admin'
        self.plugin.runtime.run = AsyncMock(return_value=base.runtime_mod.BridgeResult(
            text='', session_id='quiet', terminal=True, turn_id='empty-result'))
        self.submit(event); await self.drain()
        state = self.plugin._conversation_state()
        task = state.list(event.unified_msg_origin, include_conversations=True)[0]
        self.assertEqual(task['status'], 'blocked')
        self.assertIn('没有收到此任务的完整结果', task['error'])
        self.assertEqual(event.sent, [])
        with state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM qq_reply_outbox').fetchone()[0], 0)
        self.plugin.runtime.run.assert_awaited_once()

    async def test_group_empty_result_is_recorded_without_boilerplate_notice(self):
        await self.assert_empty_result_is_quiet(False)

    async def test_private_empty_result_is_recorded_without_boilerplate_notice(self):
        await self.assert_empty_result_is_quiet(True)

    async def start_direct_runtime(self):
        self.plugin.config['group_live_inbox'] = True
        async def run(**kwargs):
            self.calls.append(kwargs)
            self.entered.set()
            await self.release.wait()
            chat = kwargs['chat']
            text = ''.join('[[QQ_MESSAGE:'+mid+']]answer-'+chat['_group_inbox'].items[mid]['sender_id']+'[[/QQ_MESSAGE]]'
                           for mid in chat['_group_batch'])
            return base.runtime_mod.BridgeResult(text=text, session_id='direct', terminal=True, turn_id='turn-'+str(len(self.calls)))
        self.plugin.runtime.run = run

    async def test_single_result_completes_without_discovery_or_inbox_tool_calls(self):
        await self.start_direct_runtime()
        event = base.Event(1, text='计算 17×23')
        self.submit(event)
        await self.entered.wait()
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(event.sent), 1)
        state = self.plugin._conversation_state()
        task = state.list(event.unified_msg_origin, include_conversations=True)[0]
        self.assertEqual(task['status'], 'completed')
        self.assertTrue(state.receipts(task['id'], 'terminal'))
        with state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM qq_reply_outbox').fetchone()[0], 1)
        self.assertIn('不必再调用工具重复读取', self.calls[0]['prompt'])

    async def test_late_unread_message_enters_next_round_with_own_reply(self):
        await self.start_direct_runtime()
        first, late = base.Event(1, sender='alice'), base.Event(2, sender='bob')
        self.submit(first)
        await self.entered.wait()
        await self.plugin.bridge_all_messages(late)
        await self.drain()
        self.assertEqual(len(self.calls), 2)
        for event in (first, late):
            self.assertEqual(len(event.sent), 1)
            self.assertEqual(event.sent[0].chain[0].id, event.message_obj.message_id)
            self.assertEqual(event.sent[0].chain[-1].text, 'answer-'+event.sender)
        self.assertTrue(all(t['status']=='completed' for t in self.plugin._conversation_state().list(first.unified_msg_origin, include_conversations=True)))

    async def test_repeated_final_body_does_not_repeat_tool_delivered_reply(self):
        self.plugin.config['group_live_inbox'] = True
        event = base.Event(1)
        async def run(**kwargs):
            await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply',
                {'message_id':'1','reply_id':'part-final','kind':'final','text':'answer'})
            return base.runtime_mod.BridgeResult(text='[[QQ_MESSAGE:1]]answer[[/QQ_MESSAGE]]',
                terminal=True, session_id='direct', turn_id='one')
        self.plugin.runtime.run = run
        self.submit(event)
        await self.drain()
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(self.plugin._conversation_state().list(event.unified_msg_origin, include_conversations=True)[0]['status'], 'completed')

    async def test_new_round_telemetry_does_not_overwrite_previous_recipient(self):
        await self.start_direct_runtime()
        original = self.plugin.runtime.run
        async def run(**kwargs):
            chat = kwargs['chat']
            self.plugin._record_runtime_observation(chat, {'runId':'run-'+chat['_group_batch'][0],
                'executionStartedAt':100,'phase':'preparing','runtimeSubmissionCount':1})
            result = await original(**kwargs)
            self.plugin._record_runtime_observation(chat, {'runId':'run-'+chat['_group_batch'][0],
                'terminalObservedAt':103,'phase':'awaiting_delivery'})
            return result
        self.plugin.runtime.run = run
        first, late = base.Event(1), base.Event(2)
        self.submit(first)
        await self.entered.wait()
        await self.plugin.bridge_all_messages(late)
        await self.drain()
        state = self.plugin._conversation_state()
        with state.db() as db:
            rows = db.execute('SELECT run_id,snapshot FROM task_runtime_observations ORDER BY run_id').fetchall()
        self.assertEqual([row['run_id'] for row in rows], ['run-1','run-2'])
        self.assertTrue(all(not json.loads(row['snapshot'])['sharedRun'] for row in rows))

    async def test_one_lost_delivery_receipt_does_not_discard_other_peoples_results(self):
        self.plugin.config['group_live_inbox'] = True
        first, second = base.Event(1, sender='alice'), base.Event(2, sender='bob')
        attempts = []
        async def lose_receipt(chain):
            attempts.append(chain)
            first.sent.append(chain)  # Gateway accepted it, but its response was lost.
            raise TimeoutError('simulated lost QQ receipt')
        first.send = lose_receipt
        async def run(**kwargs):
            self.calls.append(kwargs);self.entered.set();await self.release.wait()
            inbox=kwargs['chat']['_group_inbox'];inbox.snapshot()
            return base.runtime_mod.BridgeResult(text='[[QQ_MESSAGE:1]]answer-alice[[/QQ_MESSAGE]][[QQ_MESSAGE:2]]answer-bob[[/QQ_MESSAGE]]',session_id='direct',terminal=True,turn_id='final-batch')
        self.plugin.runtime.run = run
        self.submit(first);await self.entered.wait()
        await self.plugin.bridge_all_messages(second);await self.drain()
        state=self.plugin._conversation_state()
        tasks={task['owner']:task for task in state.list(first.unified_msg_origin, include_conversations=True)}
        self.assertEqual(set(tasks),{'alice','bob'})
        self.assertEqual(len(self.calls),1,'already generated results must not be regenerated')
        self.assertEqual(len(attempts),1,'uncertain delivery must not trigger another QQ send')
        self.assertEqual(len(second.sent),1)
        self.assertEqual(second.sent[0].chain[0].id,'2')
        self.assertEqual(second.sent[0].chain[-1].text,'answer-bob')
        self.assertEqual(tasks['alice']['status'],'blocked')
        self.assertEqual(tasks['bob']['status'],'completed')
        self.assertTrue(state.receipts(tasks['bob']['id'],'terminal'))
        with state.db() as db:
            self.assertEqual(db.execute("SELECT state FROM qq_reply_outbox WHERE task_id=?",(tasks['alice']['id'],)).fetchone()[0],'sending')
        reopened=base.state_module.ConversationState(self.plugin.store.path)
        with self.assertRaisesRegex(RuntimeError,'未确认'):
            reopened.reserve_reply(first.unified_msg_origin,tasks['alice']['id'],'1','new-reply-id','changed-body','final')

    async def test_private_lost_receipt_does_not_send_an_extra_failure_notice(self):
        self.plugin.config['private_live_inbox']=True
        event=base.Event(1,sender='admin',group='',text='计算 17×23')
        event.unified_msg_origin='qq:FriendMessage:admin'
        event.get_session_id=lambda:'admin'
        attempts=[]
        async def lose_receipt(chain):
            attempts.append(chain);raise TimeoutError('simulated lost private receipt')
        async def run(**kwargs):
            self.calls.append(kwargs)
            return base.runtime_mod.BridgeResult(text='391',session_id='private',terminal=True,turn_id='private-final')
        event.send=lose_receipt;self.plugin.runtime.run=run
        self.submit(event);await self.drain()
        self.assertEqual(len(attempts),1)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.plugin._conversation_state().list(event.unified_msg_origin, include_conversations=True)[0]['status'],'blocked')
        self.assertEqual(self.plugin._active_events,{})

    async def test_pc_admin_delivery_failure_leaves_legacy_task_waiting(self):
        self.plugin.config['private_live_inbox']=True
        event=base.Event(1,sender='admin',group='',text='计算 17×23')
        event.unified_msg_origin='qq:FriendMessage:admin';event.get_session_id=lambda:'admin'
        self.plugin.store.ensure_chat(event.unified_msg_origin,'private','admin')
        self.plugin.store.set_mode(event.unified_msg_origin,'pc_admin')
        task=self.plugin.store.create_admin_task(event.unified_msg_origin,'p','calculation','simulated')
        self.plugin._ensure_admin_context=lambda *args:(object(),task)
        self.plugin._project_payload=lambda *args:{}
        self.plugin._build_prompt=lambda *args:'isolated goal'
        async def lose_receipt(chain):raise TimeoutError('simulated receipt loss')
        async def run(**kwargs):return base.runtime_mod.BridgeResult(text='391',session_id='pc',terminal=True,turn_id='pc-final')
        event.send=lose_receipt;self.plugin.runtime.run=run
        self.submit(event);await self.drain()
        self.assertEqual(self.plugin.store.get_admin_task(task['id'])['status'],'waiting')

    async def test_invalid_middle_answer_keeps_other_recipients_terminal_confirmation(self):
        self.plugin.config['group_live_inbox'] = True
        events=[base.Event(i,sender=name,text='请完成计算') for i,name in enumerate(('alice','bob','carol'),1)]
        async def run(**kwargs):
            self.calls.append(kwargs);self.entered.set();await self.release.wait()
            kwargs['chat']['_group_inbox'].snapshot()
            return base.runtime_mod.BridgeResult(text='[[QQ_MESSAGE:1]]answer-alice[[/QQ_MESSAGE]][[QQ_MESSAGE:2]]12:30[[/QQ_MESSAGE]][[QQ_MESSAGE:3]]answer-carol[[/QQ_MESSAGE]]',session_id='direct',terminal=True,turn_id='final-batch')
        self.plugin.runtime.run=run
        self.submit(events[0]);await self.entered.wait()
        for event in events[1:]:await self.plugin.bridge_all_messages(event)
        await self.drain()
        state=self.plugin._conversation_state()
        tasks={task['owner']:task for task in state.list(events[0].unified_msg_origin, include_conversations=True)}
        self.assertEqual(len(self.calls),1)
        for event in (events[0],events[2]):
            with self.subTest(sender=event.sender):
                self.assertEqual(len(event.sent),1)
                self.assertEqual(event.sent[0].chain[-1].text,'answer-'+event.sender)
                self.assertEqual(tasks[event.sender]['status'],'completed')
                self.assertTrue(state.receipts(tasks[event.sender]['id'],'terminal'))
        self.assertEqual(tasks['bob']['status'],'blocked')
        self.assertFalse(any('12:30' in chain.chain[-1].text for chain in events[1].sent))


if __name__ == '__main__': unittest.main()
