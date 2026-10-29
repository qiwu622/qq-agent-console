"""Real ingress/reply regression for the October 29 private conversation."""
import asyncio
import unittest

import test_group_concurrency as base


class LiveContinuityTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    async def start(self):
        self.plugin.config['group_live_inbox'] = True
        root = base.Event(1, sender='alice', text='检查接口，测十次并核对模型')
        self.submit(root)
        await asyncio.wait_for(self.entered.wait(), 2)
        return root, self.plugin._group_inboxes[root.unified_msg_origin]

    async def test_live_supplements_share_goal_and_do_not_become_false_failures(self):
        root, inbox = await self.start()
        followups = [base.Event(i + 2, sender='alice', text=text) for i, text in enumerate(
            ('就是p0的号再测10次', '每次就问上次那个问题', '知道了吗？', '测到哪了？'))]
        for event in followups:
            await self.plugin.bridge_all_messages(event)
        self.assertEqual(len({x['task_id'] for x in inbox.items.values()}), 1)
        inbox.snapshot()
        for message_id in ('4', '5'):
            await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
                message_id=message_id, reply_id='answer', kind='progress', text='已按新要求处理，目前完成三次。'))
        self.assertFalse(inbox.items['1']['proposed_final'])
        await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
            message_id='1', reply_id='result', kind='final', text='十次结果已核对。'))
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(all(x['status'] == 'completed' for x in inbox.items.values()))
        self.assertEqual(sum(len(e.sent) for e in [root, *followups]), 3)

    async def test_chat_reply_cannot_finish_work_or_be_blocked_by_its_unread_file(self):
        root, inbox = await self.start()
        chat = base.Event(2, sender='alice', text='好无聊')
        await self.plugin.bridge_all_messages(chat)
        self.assertEqual(inbox.items['1']['task_id'], inbox.items['2']['task_id'])
        state = self.plugin._conversation_state()
        task = inbox.items['1']['task_id']
        state.update(task, progress='正在读取文档第二页')
        original = state.missing_attachments
        state.missing_attachments = lambda _: ['not-yet-read']
        try:
            await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
                message_id='2', reply_id='chat', kind='final', text='我在，你想聊什么？'))
        finally:
            state.missing_attachments = original
        self.assertFalse(inbox.items['1']['proposed_final'])
        self.assertTrue(inbox.items['2']['proposed_final'])
        self.assertEqual(state.get(task)['progress'], '正在读取文档第二页')
        self.assertEqual(state.get(task)['result'], '')
        self.assertEqual(state.get(task)['status'], 'running')
        self.assertFalse(self.tasks[0].done())
        with self.assertRaises(ValueError):
            await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
                message_id='2', covered_message_ids=['1', '2'], reply_id='bad', kind='final', text='不能代结工作。'))
        await self.drain()

    async def test_explicit_new_goal_and_other_sender_remain_isolated(self):
        root, inbox = await self.start()
        for event in (base.Event(2, sender='bob', text='每次就问上次那个问题'),
                      base.Event(3, sender='alice', text='新任务：整理另一份文档')):
            await self.plugin.bridge_all_messages(event)
        self.assertEqual(len({x['task_id'] for x in inbox.items.values()}), 3)
        await self.plugin.bridge_all_messages(base.Event(4, sender='alice', text='字数限制三百字'))
        self.assertEqual(inbox.items['4']['task_id'], inbox.items['3']['task_id'])
        with self.assertRaises(ValueError):
            await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
                message_id='1', covered_message_ids=['1', '2'], reply_id='bad', kind='final', text='不可跨人'))
        await self.drain()

    async def test_final_work_reply_does_not_silently_cover_unanswered_checkin(self):
        root, inbox = await self.start()
        await self.plugin.bridge_all_messages(base.Event(2, sender='alice', text='人呢？先回复我'))
        inbox.snapshot()
        missing = base.runtime_mod.CodexBridgeRuntime._unanswered_final(
            inbox, '[[QQ_MESSAGE:1]]原工作的结果[[/QQ_MESSAGE]]')
        self.assertEqual([x['message_id'] for x in missing], ['2'])
        await self.drain()

    async def test_plain_answer_to_last_seen_insertion_reaches_its_origin(self):
        root, inbox = await self.start()
        await self.plugin._group_reply(root.unified_msg_origin, inbox, dict(
            message_id='1', reply_id='result', kind='final', text='原工作已完成。'))
        late = base.Event(2, sender='alice', text='知道了吗？')
        await self.plugin.bridge_all_messages(late)
        inbox.snapshot()
        result = base.runtime_mod.BridgeResult(text='知道，按你的补充来。', session_id='isolated', terminal=True)
        await self.plugin._send_group_result(inbox, dict(umo=root.unified_msg_origin, _group_batch=['1']), result)
        self.assertEqual(len(late.sent), 1)
        self.assertEqual(late.sent[0].chain[0].id, '2')
        self.assertEqual(inbox.items['2']['status'], 'completed')
        await self.drain()


if __name__ == '__main__':
    unittest.main()
