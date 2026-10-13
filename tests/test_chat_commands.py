"""Read-only chat controls use the real intake and isolated SQLite, never a model."""
import asyncio
import json
import unittest

import test_group_concurrency as base


class ChatCommandTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    def message(self, number, text, sender='alice', group='123'):
        event = base.Event(number, text=text, sender=sender, group=group)
        event.unified_msg_origin = 'qq:GroupMessage:' + group if group else 'qq:FriendMessage:' + sender
        if not group:
            event.get_session_id = lambda: sender
        return event

    def task(self, title, status='running', owner='alice', umo='qq:GroupMessage:123'):
        state = self.plugin._conversation_state()
        row = state.create(umo=umo, owner=owner, title=title, mode='normal')
        return state.update(row['id'], status=status)

    def reply(self, event):
        return '\n'.join(getattr(component, 'text', '')
                         for chain in event.sent for component in chain.chain)

    async def test_current_tasks_does_not_hide_old_unfinished_task_behind_history(self):
        older = self.task('仍在处理的旧任务')
        for i in range(15):
            self.task('已经完成-' + str(i), 'completed')
        event = self.message(1, '当前任务')
        await self.plugin.bridge_all_messages(event)
        self.assertIn(older['id'], self.reply(event))
        self.assertNotIn('已经完成-', self.reply(event))
        self.assertEqual(self.calls, [])

    async def test_status_query_is_not_consumed_as_pending_question_answer(self):
        event = self.message(2, '任务进度')
        self.task('原始目标')
        self.plugin._pending_interactions[event.unified_msg_origin] = {'sender_id': 'alice'}
        consumed = []
        async def resolve(*args):
            consumed.append(args)
        self.plugin._resolve_interaction = resolve
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(consumed, [])
        self.assertIn('原始目标', self.reply(event))

    async def test_codex_status_bypasses_busy_execution_slot(self):
        event = self.message(3, '/codex status')
        older = self.task('真正执行中的目标')
        queue = self.plugin._turn_queue
        ticket = queue.reserve(event.unified_msg_origin, 'alice', group=True)
        await queue.wait(ticket)
        try:
            request = self.submit(event)
            await asyncio.wait_for(asyncio.shield(request), 0.5)
            self.assertIn(older['id'], self.reply(event))
            self.assertEqual(self.calls, [])
        finally:
            queue.release(ticket)

    async def test_help_and_unknown_bot_command_do_not_create_tasks(self):
        self.plugin.config['group_live_inbox'] = True
        for number, text in enumerate(('机器人帮助', '/bot help', '/bot tyop', '/codex help'), 10):
            event = self.message(number, text)
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertIn('机器人使用帮助', self.reply(event))
        self.assertEqual(self.plugin._conversation_state().list(), [])
        self.assertEqual(self.calls, [])

    async def test_my_tasks_filter_owner_before_applying_limit(self):
        mine = self.task('我的较早任务')
        for i in range(8):
            self.task('其他人的任务-' + str(i), owner='bob')
        event = self.message(20, '我的任务')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(mine['id'], self.reply(event))
        self.assertNotIn('其他人的任务', self.reply(event))
        self.assertIn('未完成 1 项', self.reply(event))

    async def test_group_and_normal_private_cannot_query_another_window(self):
        secret = self.task('另一个私聊目标', umo='qq:FriendMessage:private-owner')
        for number, group, sender in ((21, '123', 'admin'), (22, '', 'alice')):
            event = self.message(number, '任务详情 ' + secret['id'], sender=sender, group=group)
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertNotIn(secret['title'], self.reply(event))
            self.assertIn('没有找到', self.reply(event))

    async def test_admin_private_can_query_global_but_my_tasks_is_local(self):
        secret = self.task('另一个窗口目标', umo='qq:FriendMessage:private-owner')
        event = self.message(23, '任务详情 ' + secret['id'], sender='admin', group='')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(secret['title'], self.reply(event))
        mine = self.message(24, '我的任务', sender='admin', group='')
        await asyncio.wait_for(self.submit(mine), 0.5)
        self.assertNotIn(secret['title'], self.reply(mine))

    async def test_task_detail_distinguishes_completion_from_unknown_delivery(self):
        task = self.task('已有结果但没有回执', 'completed')
        event = self.message(25, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('已完成', self.reply(event))
        self.assertIn('尚无送达确认', self.reply(event))
        self.assertNotIn('QQ 已确认送达', self.reply(event))

    async def test_detail_requires_valid_final_receipt_not_progress_or_malformed_ack(self):
        task = self.task('核对送达')
        state = self.plugin._conversation_state()
        args = (task['umo'], task['id'], 'original')
        valid = json.dumps([{'transport': 'onebot', 'message_id': 123, 'status': 'ok'}])
        state.reserve_reply(*args, 'progress', 'progress text', 'progress')
        state.sent_reply(*args, 'progress', valid)
        event = self.message(26, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('尚无送达确认', self.reply(event))
        state.reserve_reply(*args, 'final', 'final text', 'final')
        for number, receipt in enumerate(('{}', '{"message_id":true}', 'broken'), 27):
            state.sent_reply(*args, 'final', receipt)
            event = self.message(number, '任务详情 ' + task['id'])
            await self.plugin.bridge_all_messages(event)
            self.assertIn('送达结果待核对', self.reply(event))
        state.sent_reply(*args, 'final', valid)
        event = self.message(30, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('QQ 已确认送达', self.reply(event))
        self.assertEqual(state.get(task['id'])['status'], 'running')

    async def test_queries_during_watch_do_not_consume_budget_or_change_goal(self):
        self.plugin.config['group_live_inbox'] = True
        state = self.plugin._conversation_state()
        umo = 'qq:GroupMessage:123'
        self.plugin.store.ensure_chat(umo, 'group', '123')
        root = self.plugin.store.add_message(umo=umo, message_id='root', sender_id='alice', sender_name='alice', sent_at=1, text='处理图片', attachments=[])
        task = state.admit(root)['task_id']
        before_watch = state.start_watch(umo, task, root)[0]
        before_task = state.get(task)
        for number, text in enumerate(('我的任务', '机器人帮助', '任务进度'), 40):
            event = self.message(number, text)
            event.message_obj.message = []  # The active follow-up watch admits this sender.
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertTrue(event.sent)
        self.assertEqual(state.backfill_watch(before_watch), [])
        self.assertEqual(state.watch_status(umo, task)[0]['received'], 0)
        self.assertEqual(state.get(task), before_task)
        self.assertEqual(len(state.rows(umo)), 1)

    async def test_old_queries_are_skipped_when_watch_starts_later(self):
        state = self.plugin._conversation_state()
        umo = 'qq:GroupMessage:123'
        self.plugin.store.ensure_chat(umo, 'group', '123')
        root = self.plugin.store.add_message(umo=umo, message_id='root', sender_id='alice', sender_name='alice', sent_at=1, text='处理图片', attachments=[])
        task = state.admit(root)['task_id']
        await self.plugin.bridge_all_messages(self.message(50, '当前任务'))
        watch = state.start_watch(umo, task, root)[0]
        self.assertEqual(state.backfill_watch(watch), [])
        self.assertEqual(state.watch_status(umo, task)[0]['received'], 0)

    async def test_duplicate_query_has_one_reply_and_no_model_turn(self):
        event = self.message(51, '当前任务')
        await self.plugin.bridge_all_messages(event)
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(self.calls, [])

    async def test_recent_tasks_includes_interruption_and_complete_history(self):
        task = self.task('上轮中断', 'interrupted')
        self.task('已完成记录', 'completed')
        event = self.message(52, '最近任务')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('未完成 0 项', self.reply(event))
        self.assertIn('已中断', self.reply(event))
        self.assertIn(task['id'], self.reply(event))
        self.assertIn('已完成记录', self.reply(event))

    async def test_plain_request_mentions_status_without_becoming_control(self):
        event = self.message(53, '请开发一个机器人状态页面')
        request = self.submit(event)
        await asyncio.wait_for(self.entered.wait(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(request.done())
