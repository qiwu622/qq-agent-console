"""Interrupted actors must retire observed work without replaying it."""
import asyncio
import unittest

import test_group_concurrency as base


class InboxInterruptionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    def event(self, number, private=False):
        event = base.Event(number, sender='admin' if private else 'user-'+str(number),
                           group='' if private else '123')
        if private:
            event.unified_msg_origin = 'qq:FriendMessage:admin'
            event.get_session_id = lambda: 'admin'
        return event

    async def start(self, private=False):
        self.plugin.config['group_live_inbox'] = True
        event = self.event(1, private)
        actor = self.submit(event)
        await asyncio.wait_for(self.entered.wait(), 2)
        return event, actor, self.plugin._conversation_state()

    async def interrupt(self, actor):
        actor.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await actor
        self.assertFalse(self.plugin._group_inboxes)
        self.assertFalse(self.plugin._active_events)
        self.assertFalse(self.plugin._active_runs)
        self.assertFalse(self.plugin._request_tasks)
        self.assertEqual(self.plugin._turn_queue.total, 0)

    async def check_active_interrupt(self, private=False, read_late=False):
        first, actor, state = await self.start(private)
        late = self.event(2, private)
        await self.plugin.bridge_all_messages(late)
        inbox = self.plugin._group_inboxes[first.unified_msg_origin]
        if read_late:
            inbox.snapshot()
        ids = {mid: item['task_id'] for mid, item in inbox.items.items()}
        await self.interrupt(actor)
        self.assertEqual(state.item(inbox.items['1']['row_id'])['state'], 'blocked')
        self.assertEqual(state.get(ids['1'])['status'], 'blocked')
        self.assertIn('核对', state.get(ids['1'])['error'])
        expected = 'blocked' if read_late else 'queued'
        self.assertEqual(state.item(inbox.items['2']['row_id'])['state'], expected)
        self.assertEqual(state.get(ids['2'])['status'], expected)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(first.sent or late.sent)
        self.assertEqual(len(state.rows(first.unified_msg_origin)), 0 if read_late else 1)

    async def test_cancelled_group_turn_blocks_observed_work_keeps_unread_queued(self):
        await self.check_active_interrupt()

    async def test_cancelled_private_turn_blocks_observed_work_keeps_unread_queued(self):
        await self.check_active_interrupt(private=True)

    async def test_cancelled_steered_followup_is_not_automatically_replayed(self):
        await self.check_active_interrupt(read_late=True)

    async def test_pc_admin_interruption_releases_legacy_running_status(self):
        event = self.event(1, private=True)
        self.plugin.store.ensure_chat(event.unified_msg_origin, 'private', 'admin')
        self.plugin.store.set_mode(event.unified_msg_origin, 'pc_admin')
        legacy = self.plugin.store.create_admin_task(event.unified_msg_origin, 'isolated', 'task', 'mock')
        self.plugin._ensure_admin_context = lambda *args: (object(), legacy)
        self.plugin._project_payload = lambda *args: {}
        self.plugin._build_prompt = lambda *args: 'isolated goal'
        _, actor, _ = await self.start(private=True)
        await self.interrupt(actor)
        self.assertEqual(self.plugin.store.get_admin_task(legacy['id'])['status'], 'waiting')

    async def test_waiting_for_materials_is_preserved_on_interruption(self):
        event, actor, state = await self.start()
        inbox = self.plugin._group_inboxes[event.unified_msg_origin]
        await self.plugin._group_reply(event.unified_msg_origin, inbox,
            {'message_id': '1', 'reply_id': 'ask', 'kind': 'needs_input', 'text': '请发图片。'})
        await self.interrupt(actor)
        self.assertEqual(state.list(event.unified_msg_origin, include_conversations=True)[0]['status'], 'waiting')
        self.assertEqual(len(event.sent), 1)

    async def test_delivered_final_without_terminal_stays_inspectable(self):
        event, actor, state = await self.start()
        inbox = self.plugin._group_inboxes[event.unified_msg_origin]
        await self.plugin._group_reply(event.unified_msg_origin, inbox,
            {'message_id': '1', 'reply_id': 'answer', 'kind': 'final', 'text': 'result'})
        task_id = inbox.items['1']['task_id']
        await self.interrupt(actor)
        task = state.get(task_id)
        self.assertEqual(task['status'], 'blocked')
        self.assertEqual(task['result'], 'result')
        self.assertFalse(state.receipts(task_id, 'terminal'))
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(state.rows(event.unified_msg_origin), [])
        with state.db() as db:
            self.assertEqual(db.execute('SELECT state FROM qq_reply_outbox').fetchone()[0], 'sent')

    async def test_cancelled_before_runtime_keeps_accepted_request_queued(self):
        self.plugin.config['group_live_inbox'] = True
        event = self.event(1)
        waiting = asyncio.Event()
        async def wait(_):
            waiting.set()
            await self.release.wait()
        self.plugin._turn_queue.wait = wait
        actor = self.submit(event)
        await asyncio.wait_for(waiting.wait(), 2)
        state = self.plugin._conversation_state()
        await self.interrupt(actor)
        self.assertEqual(len(state.rows(event.unified_msg_origin)), 1)
        self.assertEqual(state.list(event.unified_msg_origin, include_conversations=True)[0]['status'], 'queued')
        self.assertFalse(self.calls or event.sent)

    async def test_unhandled_dispatch_failure_retires_observed_work(self):
        async def dispatch(*args):
            self.entered.set()
            await self.release.wait()
            raise OSError('simulated local dispatch failure')
        self.plugin._dispatch = dispatch
        event, actor, state = await self.start()
        self.release.set()
        await asyncio.wait_for(actor, 2)
        task = state.list(event.unified_msg_origin, include_conversations=True)[0]
        self.assertEqual(task['status'], 'blocked')
        self.assertIn('simulated local dispatch failure', task['error'])
        self.assertEqual(state.rows(event.unified_msg_origin), [])
        self.assertFalse(event.sent)


if __name__ == '__main__':
    unittest.main()
