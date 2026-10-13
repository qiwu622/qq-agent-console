"""Continuation routing must retain goals and requester boundaries without a model."""
import asyncio
import unittest

import test_conversation_state as durable
import test_group_concurrency as base


class ContinuationStateTests(unittest.TestCase):
    setUp = durable.DurableStateTests.setUp
    message = durable.DurableStateTests.message

    def test_bare_continue_without_goal_does_not_create_empty_task(self):
        for number, text in enumerate(('继续', '继续吧。', '请继续', '接着做', '继续执行！')):
            row = self.message(str(number), text=text)
            with self.assertRaisesRegex(ValueError, '没有可继续'):
                self.state.admit(row)
            self.assertIsNone(self.state.item(row))
        self.assertEqual(self.state.list(), [])

    def test_new_comparison_is_not_a_confirmation_of_an_old_goal(self):
        original = self.state.admit(self.message('first', text='请写一首诗'))['task_id']
        row = self.message('comparison', text='对比这两个框架的特点')
        self.assertNotEqual(self.state.admit(row)['task_id'], original)

    def test_ambiguous_continuation_lists_owned_goal_titles_and_choice_instructions(self):
        first = self.state.admit(self.message('first', text='分析第一份试卷'))['task_id']
        second = self.state.admit(self.message('second', text='新任务：整理读书笔记'))['task_id']
        private = self.state.create(umo='other', owner='u', title='其他窗口的私密内容', mode='normal')
        other = self.state.create(umo='g', owner='other', title='别人的任务内容', mode='normal')
        row = self.message('ambiguous', text='继续，先给出前三题的答案')
        with self.assertRaises(ValueError) as raised:
            self.state.admit(row)
        feedback = str(raised.exception)
        for value in (first, second, '分析第一份试卷', '整理读书笔记', '继续任务', '补充内容'):
            self.assertIn(value, feedback)
        for task in (private, other):
            self.assertNotIn(task['id'], feedback)
            self.assertNotIn(task['title'], feedback)
        self.assertIsNone(self.state.item(row))

    def test_unavailable_explicit_target_explains_scope_without_disclosing_it(self):
        other = self.state.create(umo='g', owner='someone-else', title='其他人的目标', mode='normal')
        row = self.message('foreign', text='继续任务 ' + other['id'])
        with self.assertRaisesRegex(ValueError, '当前窗口.*自己的.*未完成任务') as raised:
            self.state.admit(row)
        self.assertNotIn(other['title'], str(raised.exception))
        self.assertIsNone(self.state.item(row))

    def test_complete_goal_starting_with_continue_still_creates_task(self):
        row = self.message('goal', text='继续写一首关于雨夜的诗')
        task = self.state.admit(row)['task_id']
        self.assertEqual(self.state.get(task)['title'], '继续写一首关于雨夜的诗')

    def test_short_confirmation_and_explicit_task_keep_original_goal_and_receipts(self):
        original = self.state.admit(self.message('first', text='请分析方案'))['task_id']
        self.state.receipt(original, 'tool_result', 'already-executed', '不可重复执行的凭据')
        for number, text in enumerate(('对。', '是的，先写摘要', '请继续', '继续任务 ' + original)):
            row = self.message(str(number), text=text)
            self.assertEqual(self.state.admit(row)['task_id'], original)
        self.assertEqual(len(self.state.list()), 1)
        self.assertEqual(len(self.state.receipts(original)), 1)

    def test_bare_continue_with_new_attachment_can_start_attachment_task(self):
        row = self.store.add_message(umo='g', message_id='attachment', sender_id='u', sender_name='u',
            sent_at=1000, text='继续', attachments=[{'type': 'image', 'url': 'https://example.invalid/image.png'}])
        self.assertIsNotNone(self.state.admit(row))
        self.assertEqual(len(self.state.required_attachments(self.state.item(row)['task_id'])), 1)

    def test_closed_task_is_not_reopened_by_bare_continue(self):
        root = self.message('closed', text='已经结束的目标')
        task = self.state.admit(root)['task_id']
        self.state.mark(root, 'completed')
        row = self.message('continue', text='继续')
        with self.assertRaisesRegex(ValueError, '没有可继续'):
            self.state.admit(row)
        self.assertEqual(self.state.get(task)['status'], 'completed')

    def test_choices_are_bounded_with_all_owned_tasks_still_accessible(self):
        for i in range(8):
            self.state.create(umo='g', owner='u', title=f'任务标题 {i}', mode='normal')
        row = self.message('ambiguous', text='继续')
        with self.assertRaises(ValueError) as raised:
            self.state.admit(row)
        feedback = str(raised.exception)
        self.assertIn('8 个未完成任务', feedback)
        self.assertEqual(feedback.count('任务标题'), 5)
        self.assertIn('我的任务', feedback)


class ContinuationIngressTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    async def test_duplicate_ambiguity_prompt_is_sent_at_most_once(self):
        self.plugin.config['group_live_inbox'] = True
        state = self.plugin._conversation_state()
        for title in ('第一项工作', '第二项工作'):
            state.create(umo='qq:GroupMessage:123', owner='alice', title=title, mode='normal')
        first = base.Event(1, sender='alice', text='继续')
        duplicate = base.Event(1, sender='alice', text='继续')
        for event in (first, duplicate):
            await asyncio.wait_for(self.submit(event), 1)
        self.assertEqual(len(first.sent), 1)
        self.assertEqual(duplicate.sent, [])
        self.assertEqual(self.calls, [])

    async def test_duplicate_rejected_message_cannot_be_admitted_after_candidates_change(self):
        self.plugin.config['group_live_inbox'] = True
        state = self.plugin._conversation_state()
        tasks = [state.create(umo='qq:GroupMessage:123', owner='alice', title=title, mode='normal')
                 for title in ('第一项工作', '第二项工作')]
        first = base.Event(1, sender='alice', text='继续')
        await asyncio.wait_for(self.submit(first), 1)
        state.update(tasks[1]['id'], status='completed')
        duplicate = base.Event(1, sender='alice', text='继续')
        await asyncio.wait_for(self.submit(duplicate), 1)
        row = self.plugin.store.message_detail(first.unified_msg_origin, '1')
        self.assertIsNone(state.item(row['id']))
        self.assertEqual(duplicate.sent, [])
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
