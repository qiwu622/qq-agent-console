"""Natural-chat regressions through real ingress, with isolated DB/fake QQ."""
import asyncio
import unittest

import test_group_concurrency as base
import test_conversation_state as durable


class ChatUXTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_aside_final_cannot_complete_work_even_if_classifier_misses_it(self):
        root, inbox = await self.start()
        aside = base.Event(2, sender='alice', text='为什么这么慢？')
        await self.plugin.bridge_all_messages(aside)
        inbox.snapshot()
        # Completion must not depend on an exhaustive natural-language regex.
        inbox.items['2']['reply_scope'] = 'task'
        missing = base.runtime_mod.CodexBridgeRuntime._unanswered_final(inbox,
            '[[QQ_MESSAGE:2]]接口响应偏慢，还在等返回。[[/QQ_MESSAGE]]')
        self.assertEqual([x['message_id'] for x in missing], ['1'])
        await self.plugin._group_reply(root.unified_msg_origin, inbox, {
            'message_id':'2', 'reply_id':'aside', 'kind':'final', 'text':'接口响应偏慢，还在等返回。'})
        self.assertFalse(inbox.items['1']['proposed_final'])
        state = self.plugin._conversation_state()
        self.assertEqual(state.get(inbox.items['1']['task_id'])['result'], '')
        await self.plugin._send_group_result(inbox, {'umo':root.unified_msg_origin},
            base.runtime_mod.BridgeResult(text='GROUP_DONE', session_id='fake', terminal=True))
        self.assertNotEqual(state.get(inbox.items['1']['task_id'])['status'], 'completed')

    async def test_explicit_work_coverage_can_complete_supplements(self):
        root, inbox = await self.start()
        await self.plugin.bridge_all_messages(base.Event(2, sender='alice', text='改成测五次'))
        inbox.snapshot()
        await self.plugin._group_reply(root.unified_msg_origin, inbox, {
            'message_id':'2', 'covered_message_ids':['1','2'], 'reply_id':'result',
            'kind':'final', 'text':'五次检查已完成。'})
        self.assertTrue(inbox.items['1']['proposed_final'])
        await self.drain()

    async def test_current_request_is_in_prompt_once_and_is_not_hidden_by_memory(self):
        root, inbox = await self.start()
        prompt = self.calls[0]['prompt']
        self.assertEqual(prompt.count(root.message_str), 1)
        self.assertLess(len(prompt), 4500)

    async def test_late_followup_snapshot_names_the_remaining_goal_message(self):
        root,inbox=await self.start()
        await self.plugin.bridge_all_messages(base.Event(2,sender='alice',text='改成只测五次'))
        inbox.mark(inbox.items['1'],'completed')
        snapshot=inbox.snapshot()
        self.assertEqual(snapshot['tasks'][inbox.items['2']['task_id']]['goal_message_id'],'2')

    async def test_message_addressed_to_other_member_is_not_captured_or_backfilled(self):
        root, inbox = await self.start()
        other = base.Event(2, sender='alice', text='你中午想吃什么？')
        other.message_obj.message = [base.At('bob'), base.Reply('bobs-message')]
        await self.plugin.bridge_all_messages(other)
        self.assertNotIn('2', inbox.items)
        state = self.plugin._conversation_state()
        item = inbox.items['1']
        state.start_watch(root.unified_msg_origin, item['task_id'], item['row_id'])
        watch = state.active_watch(root.unified_msg_origin, 'alice')
        row = self.plugin.store.message_detail(root.unified_msg_origin, '2')['id']
        self.assertFalse(state.consume_watch(watch, row))
        self.assertIsNone(state.item(row))

    async def test_unmentioned_attachment_or_guidance_still_joins_bot(self):
        root, inbox = await self.start()
        followup = base.Event(2, sender='alice', text='改成只测五次')
        followup.message_obj.message = []
        await self.plugin.bridge_all_messages(followup)
        self.assertEqual(inbox.items['2']['task_id'], inbox.items['1']['task_id'])

    async def test_approval_explanation_keeps_pending_and_does_not_become_a_task(self):
        event = base.Event(1, sender='alice', text='先解释一下为什么需要这个操作')
        future = asyncio.get_running_loop().create_future()
        self.plugin._pending_interactions[event.unified_msg_origin] = {
            'sender_id':'alice', 'kind':'desktop_approval', 'future':future,
            'detail':'需要重启测试服务以加载新配置。'}
        await self.plugin.bridge_all_messages(event)
        self.assertFalse(future.done())
        self.assertIn('加载新配置', event.sent[-1].chain[-1].text)
        row = self.plugin.store.message_detail(event.unified_msg_origin, '1')['id']
        self.assertIsNone(self.plugin._conversation_state().item(row))
        confirm = base.Event(2, sender='alice', text='确认')
        await self.plugin.bridge_all_messages(confirm)
        self.assertEqual(future.result(), '确认')


class CompletedReferenceTests(unittest.TestCase):
    setUp = durable.DurableStateTests.setUp
    message = durable.DurableStateTests.message

    def test_latency_investigation_is_work_not_an_aside(self):
        self.assertEqual(self.state.message_reply_scope('帮我检查为什么接口这么慢'), 'task')
        self.assertEqual(self.state.message_reply_scope('为什么这么慢？'), 'message')

    def test_completed_reference_creates_linked_revision_without_replaying_old_work(self):
        row = self.message('report', text='写一份报告')
        first = self.state.admit(row)['task_id']
        self.state.update(first, result='第一版报告正文')
        self.state.mark(row, 'completed')
        other_row = self.message('other', text='检查服务器日志')
        other = self.state.admit(other_row)['task_id']
        self.state.mark(other_row, 'running')
        target = self.state.resolve_reply_task('g','u','report')
        next_row = self.message('revise', text='[引用消息(我: 写一份报告 MSG_ID:report)] 改成三段')
        revision = self.state.admit(next_row, task_id=target)['task_id']
        self.assertNotIn(revision, (first, other))
        self.assertEqual(self.state.get(first)['status'], 'completed')
        self.assertEqual(self.state.get(other)['status'], 'running')
        self.assertEqual(self.state.get(revision)['related_id'], first)
        self.assertIn('第一版报告正文', str(self.state.task_context(revision)))
        self.assertIsNone(self.state.resolve_reply_task('g','another-user','report'))


if __name__ == '__main__': unittest.main()
