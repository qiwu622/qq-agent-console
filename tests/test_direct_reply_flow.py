"""A one-result path still goes through real inbox/receipt/terminal handling."""
import asyncio
import json
import unittest

import test_group_concurrency as base


class DirectReplyFlow(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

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
        task = state.list(event.unified_msg_origin)[0]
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
        self.assertTrue(all(t['status']=='completed' for t in self.plugin._conversation_state().list(first.unified_msg_origin)))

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
        self.assertEqual(self.plugin._conversation_state().list(event.unified_msg_origin)[0]['status'], 'completed')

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


if __name__ == '__main__': unittest.main()
