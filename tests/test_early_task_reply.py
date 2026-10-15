"""Early task replies use the real inbox/outbox, with no QQ or model calls."""
import asyncio
import unittest

import test_group_concurrency as base


class EarlyTaskReplyTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    async def exercise(self, sender, group):
        self.plugin.config.update(group_live_inbox=True, private_live_inbox=True)
        event = base.Event(1, sender=sender, group=group, text='帮我检查报错并修复')
        if not group:
            event.unified_msg_origin = 'qq:FriendMessage:' + sender
            event.get_session_id = lambda: sender
        acknowledged = asyncio.Event()

        async def run(**kwargs):
            self.calls.append(kwargs)
            inbox = kwargs['chat']['_group_inbox']
            item = inbox.items['1']
            args = dict(message_id='1', reply_id='ack:'+item['task_id'],
                        kind='progress', text='我先检查报错记录，找到原因再修复。')
            # Retrying a confirmed acknowledgement must not send it twice.
            for _ in range(2):
                await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply', args)
            acknowledged.set()
            await self.release.wait()
            return base.runtime_mod.BridgeResult(
                text='[[QQ_MESSAGE:1]]已修复并验证。[[/QQ_MESSAGE]]',
                session_id='isolated', terminal=True, turn_id='isolated-turn')

        self.plugin.runtime.run = run
        self.submit(event)
        await asyncio.wait_for(acknowledged.wait(), 5)
        state = self.plugin._conversation_state()
        task = state.list(event.unified_msg_origin)[0]
        self.assertEqual(len(event.sent), 1, 'acknowledgement must arrive before work finishes')
        if group:
            self.assertEqual(event.sent[0].chain[0].id, '1')
        self.assertEqual(task['status'], 'running', 'progress must not complete a task')
        self.assertFalse(state.receipts(task['id'], 'terminal'))
        self.assertFalse(self.tasks[0].done())
        context = state.task_context(task['id'])
        self.assertTrue(any(r['kind']=='qq_sent' and r['detail']=='progress' for r in context['receipts']))
        await self.drain()
        self.assertEqual(len(event.sent), 2)
        self.assertEqual(event.sent[-1].chain[-1].text, '已修复并验证。')
        self.assertEqual(state.get(task['id'])['status'], 'completed')
        with state.db() as db:
            rows = db.execute('SELECT kind,state FROM qq_reply_outbox ORDER BY created_at').fetchall()
        self.assertEqual([(r['kind'],r['state']) for r in rows], [('progress','sent'),('final','sent')])

    async def test_group_acknowledges_before_work_and_completes_only_after_final(self):
        await self.exercise('alice', '123')

    async def test_admin_private_acknowledges_before_work(self):
        await self.exercise('admin', '')

    async def test_public_private_acknowledges_before_work(self):
        await self.exercise('alice', '')


if __name__ == '__main__':
    unittest.main()
