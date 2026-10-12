"""Watch membership must not consume another goal or lose its durable budget."""
import asyncio
import sqlite3
import unittest

import test_conversation_state as durable
import test_group_concurrency as base


class WatchStateTests(unittest.TestCase):
    setUp = durable.DurableStateTests.setUp
    message = durable.DurableStateTests.message

    def watch(self):
        root = self.message('root')
        task = self.state.admit(root)['task_id']
        return root, task, self.state.start_watch('g', task, root)[0]

    def assert_budget_untouched(self, task):
        self.assertEqual(self.state.watch_status('g', task)[0]['received'], 0)
        with self.state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM followup_consumed').fetchone()[0], 0)

    def test_explicit_new_goal_is_not_a_watched_supplement(self):
        _, task, watch = self.watch()
        row = self.message('new', text='新任务：计算 17×23')
        self.assertFalse(self.state.consume_watch(watch, row))
        self.assertIsNone(self.state.item(row))
        self.assert_budget_untouched(task)

    def test_message_already_owned_by_another_task_does_not_use_watch_budget(self):
        _, task, watch = self.watch()
        row = self.message('new', text='另一道题')
        other = self.state.admit(row)['task_id']
        self.assertNotEqual(other, task)
        self.assertFalse(self.state.consume_watch(watch, row))
        self.assertEqual(self.state.item(row)['task_id'], other)
        self.assert_budget_untouched(task)

    def test_explicit_task_number_does_not_get_backfilled_to_another_watch(self):
        _, task, watch = self.watch()
        other = self.state.admit(self.message('other', text='新任务：另一道题'))['task_id']
        row = self.message('continue', text='继续任务 ' + other)
        self.assertFalse(self.state.consume_watch(watch, row))
        self.assertIsNone(self.state.item(row))
        self.assert_budget_untouched(task)

    def test_backfill_skips_other_tasks_and_preserves_materials_order(self):
        root = self.message('root')
        task = self.state.admit(root)['task_id']
        early = self.message('early', text='第一张')
        other = self.message('other', text='新任务：另一个目标')
        self.state.admit(other)
        late = self.message('late', text='第二张')
        watch = self.state.start_watch('g', task, root)[0]
        self.assertEqual(self.state.backfill_watch(watch), [early, late])
        self.assertEqual(self.state.watch_status('g', task)[0]['received'], 2)

    def test_task_closing_before_admission_does_not_consume_message(self):
        _, task, watch = self.watch()
        self.state.update(task, status='completed')
        row = self.message('late')
        self.assertFalse(self.state.consume_watch(watch, row))
        self.assertIsNone(self.state.item(row))
        self.assert_budget_untouched(task)

    def test_database_failure_cannot_commit_watch_count_without_inbox(self):
        _, task, watch = self.watch()
        row = self.message('late')
        with self.state.db() as db:
            db.execute("CREATE TRIGGER reject_inbox BEFORE INSERT ON conversation_inbox BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.state.consume_watch(watch, row)
        self.assertIsNone(self.state.item(row))
        self.assert_budget_untouched(task)

    def test_restarting_stopped_watch_does_not_change_active_task_to_waiting(self):
        root, task, _ = self.watch()
        self.state.stop_watch('g', task)
        self.state.mark(root, 'running')
        watches = self.state.start_watch('g', task, root)
        self.assertEqual(watches[0]['state'], 'stopped')
        self.assertEqual(self.state.get(task)['status'], 'running')

    def test_restarting_expired_watch_keeps_materials_missing_reason(self):
        root, task, _ = self.watch()
        self.now[0] += 301
        self.state.expire_watches()
        before = self.state.get(task)
        self.assertEqual(before['status'], 'blocked')
        watches = self.state.start_watch('g', task, root)
        self.assertEqual(watches[0]['state'], 'expired')
        self.assertEqual(self.state.get(task)['status'], 'blocked')
        self.assertEqual(self.state.get(task)['error'], before['error'])


class WatchIngressTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    async def test_explicit_new_goal_uses_own_task_while_watch_is_active(self):
        self.plugin.config['group_live_inbox'] = True
        first = base.Event(1, sender='alice', text='我稍后补图')
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(), 2)
        umo = first.unified_msg_origin
        await self.plugin._call_qq_tool(umo, 'qq_watch_followups', {'action': 'start', 'message_id': '1'})
        new = base.Event(2, sender='alice', text='新任务：计算 17×23')
        await self.plugin.bridge_all_messages(new)
        inbox = self.plugin._group_inboxes[umo]
        self.assertNotEqual(inbox.items['1']['task_id'], inbox.items['2']['task_id'])
        watch = self.plugin._conversation_state().watch_status(umo, inbox.items['1']['task_id'])[0]
        self.assertEqual(watch['received'], 0)

    async def start_watch(self):
        self.plugin.config['group_live_inbox'] = True
        first = base.Event(1, sender='alice', text='我稍后补图')
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(), 2)
        umo = first.unified_msg_origin
        state = self.plugin._conversation_state()
        self.now = [1000.0]
        state.clock = lambda: self.now[0]
        await self.plugin._call_qq_tool(umo, 'qq_watch_followups', {'action': 'start', 'message_id': '1'})
        return first, umo, state

    async def test_unmentioned_new_goal_uses_own_task_without_spending_old_budget(self):
        _, umo, state = await self.start_watch()
        new = base.Event(2, sender='alice', text='新任务：计算 17×23')
        new.message_obj.message = []
        await self.plugin.bridge_all_messages(new)
        inbox = self.plugin._group_inboxes[umo]
        self.assertNotEqual(inbox.items['1']['task_id'], inbox.items['2']['task_id'])
        self.assertEqual(state.watch_status(umo)[0]['received'], 0)

    async def test_new_goal_quoting_previous_request_still_creates_a_new_task(self):
        _, umo, state = await self.start_watch()
        new = base.Event(2, sender='alice', text='新任务：把这个例子用到另一题')
        new.message_obj.message.append(base.Reply('1'))
        await self.plugin.bridge_all_messages(new)
        inbox = self.plugin._group_inboxes[umo]
        self.assertNotEqual(inbox.items['1']['task_id'], inbox.items['2']['task_id'])
        self.assertEqual(state.watch_status(umo)[0]['received'], 0)

    async def test_status_query_does_not_create_task_or_consume_materials_budget(self):
        _, umo, state = await self.start_watch()
        query = base.Event(2, sender='alice', text='任务进度')
        query.message_obj.message = []
        await self.plugin.bridge_all_messages(query)
        row = self.plugin.store.message_detail(umo, '2')
        self.assertIsNone(state.item(row['id']))
        self.assertEqual(state.watch_status(umo)[0]['received'], 0)
        self.assertEqual(len(query.sent), 1)

    async def test_expiry_while_waiting_for_storage_cannot_admit_unmentioned_message(self):
        _, umo, state = await self.start_watch()
        record = self.plugin._record_incoming
        def expire(*args):
            self.now[0] += 301
            return record(*args)
        self.plugin._record_incoming = expire
        late = base.Event(2, sender='alice', text='过期材料')
        late.message_obj.message = []
        await self.plugin.bridge_all_messages(late)
        row = self.plugin.store.message_detail(umo, '2')
        self.assertIsNone(state.item(row['id']))
        self.assertNotIn('2', self.plugin._group_inboxes[umo].items)
        self.assertEqual(state.watch_status(umo)[0]['received'], 0)

    async def test_watch_start_during_storage_is_not_missed_by_dispatch(self):
        self.plugin.config['group_live_inbox'] = True
        first = base.Event(1, sender='alice', text='我稍后补图')
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(), 2)
        umo = first.unified_msg_origin
        state = self.plugin._conversation_state()
        item = self.plugin._group_inboxes[umo].items['1']
        record = self.plugin._record_incoming
        def start(*args):
            state.start_watch(umo, item['task_id'], item['row_id'])
            return record(*args)
        self.plugin._record_incoming = start
        late = base.Event(2, sender='alice', text='补充材料')
        late.message_obj.message = []
        await self.plugin.bridge_all_messages(late)
        inbox = self.plugin._group_inboxes[umo]
        self.assertIn('2', inbox.items)
        self.assertEqual(inbox.items['2']['task_id'], item['task_id'])
        self.assertEqual(state.watch_status(umo)[0]['received'], 1)


if __name__ == '__main__':
    unittest.main()
