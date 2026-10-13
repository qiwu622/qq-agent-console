"""Watch acceptance must describe a live subscription, not a successful status read."""
import asyncio
import contextvars
import json
import types
import unittest

import test_group_concurrency as base


class MonitorAcceptanceTests(base.GroupConcurrencyTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = self.plugin
        self.event = base.Event(1, sender='admin', group='', text='监控电脑任务')
        self.umo = self.event.unified_msg_origin = 'qq:FriendMessage:admin'
        self.state = p._conversation_state()
        row = p._cache_message(self.event, self.umo, 'admin', self.event.message_str, [])
        self.inbox = base.group_module.GroupInbox(self.state, self.umo)
        self.inbox.add(self.event, row, self.event.message_str, [])
        self.task_id = self.inbox.items['1']['task_id']
        p._group_inboxes = {self.umo: self.inbox}
        p._active_events[self.umo] = self.event
        p._tool_event = contextvars.ContextVar('monitor-event', default=None)
        p._desktop_monitors, p._desktop_monitor_turns = {}, {}
        p.desktop_codex_tools = types.SimpleNamespace(enabled=True)
        self.snapshot = {'active': None, 'status_known': False, 'turn_status': 'unknown', 'turn_id': 't1'}
        self.bridge_calls = 0
        async def bridge(*args, **kwargs):
            self.bridge_calls += 1
            return {'text': json.dumps(self.snapshot), 'image_urls': []}
        p.qq_tool_bridge = types.SimpleNamespace(call_tool=bridge)
        async def monitor(*args):
            await asyncio.Event().wait()
        p._monitor_desktop_thread = monitor

    async def asyncTearDown(self):
        tasks = list(self.plugin._desktop_monitors.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await super().asyncTearDown()

    async def watch(self):
        result = await self.plugin._call_qq_tool(self.umo, 'desktop_codex_watch_thread',
            {'qq_message_id': '1', 'thread_id': 'thread'})
        return json.loads(result['text'])

    def set_active_snapshot(self):
        self.snapshot = {'active': True, 'status_known': True, 'turn_status': 'inProgress', 'turn_id': 't1'}

    def stored_outcome(self):
        receipts = self.state.receipts(self.task_id, 'desktop_monitor')
        return json.loads(receipts[-1]['detail'])

    async def test_unknown_without_live_monitor_is_explicitly_not_accepted(self):
        payload = await self.watch()
        self.assertIsNone(payload['active'])
        outcome = payload['monitor']
        self.assertFalse(outcome['accepted'])
        self.assertEqual(outcome['status'], 'not_started')
        self.assertEqual(outcome['reason'], 'STATE_UNCONFIRMED')
        self.assertTrue(outcome['retryable'])
        self.assertFalse(self.plugin._desktop_monitors)
        self.assertEqual(self.state.children(self.task_id), [])
        self.assertEqual(self.stored_outcome(), outcome)
        receipt = json.loads(self.state.receipts(self.task_id, 'tool_result')[0]['detail'])
        self.assertEqual(json.loads(receipt['text'])['monitor'], outcome)

    async def test_active_registration_is_confirmed_and_repeated_watch_rechecks(self):
        self.set_active_snapshot()
        first = await self.watch()
        monitor = self.plugin._desktop_monitors[self.umo + '\x00thread']
        second = await self.watch()
        self.assertTrue(first['monitor']['accepted'])
        self.assertFalse(first['monitor']['existing'])
        self.assertEqual(second['monitor']['status'], 'watching')
        self.assertTrue(second['monitor']['existing'])
        self.assertIs(self.plugin._desktop_monitors[self.umo + '\x00thread'], monitor)
        self.assertEqual(self.bridge_calls, 2)
        self.assertEqual(len(self.state.children(self.task_id)), 1)

    async def test_unknown_reuses_live_monitor_as_recovering_without_changing_turn(self):
        self.set_active_snapshot()
        await self.watch()
        key = self.umo + '\x00thread'
        monitor = self.plugin._desktop_monitors[key]
        self.snapshot = {'active': None, 'status_known': False, 'turn_id': 'unconfirmed-turn'}
        outcome = (await self.watch())['monitor']
        self.assertTrue(outcome['accepted'])
        self.assertEqual(outcome['status'], 'recovering')
        self.assertEqual(outcome['turn_id'], 't1')
        self.assertIs(self.plugin._desktop_monitors[key], monitor)
        self.assertEqual(len(self.state.children(self.task_id)), 1)

    async def test_old_cached_acceptance_cannot_hide_unknown_or_dead_monitor(self):
        operation, _ = self.state.begin_tool(self.task_id, 'desktop_codex_watch_thread', {'thread_id': 'thread'})
        self.state.tool_result(self.task_id, operation, {'text': json.dumps({'active': True,
            'monitor': {'accepted': True, 'status': 'watching'}})})
        self.assertFalse((await self.watch())['monitor']['accepted'])
        self.set_active_snapshot()
        await self.watch()
        monitor = self.plugin._desktop_monitors[self.umo + '\x00thread']
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        self.snapshot = {'active': None, 'status_known': False}
        self.assertFalse((await self.watch())['monitor']['accepted'])
        self.assertEqual(self.bridge_calls, 3)

    async def test_pending_cancellation_is_not_a_live_monitor(self):
        self.set_active_snapshot()
        await self.watch()
        key = self.umo + '\x00thread'
        old = self.plugin._desktop_monitors[key]
        old.cancel()
        outcome = (await self.watch())['monitor']
        self.assertTrue(outcome['accepted'])
        self.assertFalse(outcome['existing'])
        self.assertIsNot(self.plugin._desktop_monitors[key], old)
        await asyncio.gather(old, return_exceptions=True)

    async def test_inactive_terminal_and_idle_never_claim_monitoring(self):
        for status, expected in [('completed', 'already_terminal'), ('failed', 'already_terminal'),
                                 ('interrupted', 'already_terminal'), ('idle', 'not_running')]:
            with self.subTest(status=status):
                self.snapshot = {'active': False, 'status_known': True, 'turn_status': status, 'turn_id': 't1'}
                outcome = (await self.watch())['monitor']
                self.assertFalse(outcome['accepted'])
                self.assertEqual(outcome['status'], expected)
                self.assertFalse(self.plugin._desktop_monitors)
                self.assertEqual(self.state.children(self.task_id), [])

    async def test_disabled_registration_does_not_claim_acceptance_or_create_child(self):
        self.set_active_snapshot()
        self.plugin.desktop_codex_tools.enabled = False
        outcome = (await self.watch())['monitor']
        self.assertFalse(outcome['accepted'])
        self.assertEqual(outcome['reason'], 'START_FAILED')
        self.assertEqual(self.state.children(self.task_id), [])

    async def test_inactive_snapshot_does_not_cancel_existing_monitor_or_promise_continuation(self):
        self.set_active_snapshot()
        await self.watch()
        key = self.umo + '\x00thread'
        monitor = self.plugin._desktop_monitors[key]
        self.snapshot.update(active=False, turn_status='completed')
        outcome = (await self.watch())['monitor']
        self.assertFalse(outcome['accepted'])
        self.assertTrue(outcome['existing'])
        self.assertEqual(outcome['status'], 'already_terminal')
        self.assertIs(self.plugin._desktop_monitors[key], monitor)
        self.assertFalse(monitor.cancelling())

    async def test_new_active_turn_is_registered_instead_of_reported_as_existing(self):
        self.set_active_snapshot()
        await self.watch()
        old = self.plugin._desktop_monitors[self.umo + '\x00thread']
        self.snapshot['turn_id'] = 't2'
        outcome = (await self.watch())['monitor']
        self.assertTrue(outcome['accepted'])
        self.assertFalse(outcome['existing'])
        self.assertEqual(outcome['turn_id'], 't2')
        self.assertTrue(old.cancelling())
        await asyncio.gather(old, return_exceptions=True)

    async def test_status_read_failure_is_not_recorded_as_uncertain_external_operation(self):
        async def failed(*args, **kwargs):
            raise RuntimeError('desktop status unavailable')
        self.plugin.qq_tool_bridge.call_tool = failed
        with self.assertRaisesRegex(RuntimeError, 'desktop status unavailable'):
            await self.watch()
        self.assertFalse(self.state.receipts(self.task_id, 'tool_started'))
        self.assertFalse(self.plugin._desktop_monitors)
        self.assertFalse(self.state.children(self.task_id))

    async def test_large_status_still_preserves_compact_acceptance_receipt(self):
        self.snapshot['latest_commentary'] = 'x' * 17000
        outcome = (await self.watch())['monitor']
        self.assertEqual(self.stored_outcome(), outcome)
        self.assertFalse(outcome['accepted'])

    async def test_managed_watch_prevents_a_second_legacy_monitor(self):
        self.set_active_snapshot()
        p = self.plugin
        p.desktop_watch_store = types.SimpleNamespace(clock=lambda:1000,allowed=lambda _:True,
            rows=lambda _:[{'thread_id':'thread','state':'watching','expires_at':2000,'turn_id':'t1'}])
        p._managed_desktop_task = types.SimpleNamespace(done=lambda:False,cancelling=lambda:False)
        outcome = (await self.watch())['monitor']
        self.assertTrue(outcome['accepted'])
        self.assertTrue(outcome['existing'])
        self.assertFalse(p._desktop_monitors)
        p._start_desktop_monitor(self.umo,'thread','t2')
        self.assertFalse(p._desktop_monitors)
        self.snapshot.update(active=None,status_known=False)
        self.assertEqual((await self.watch())['monitor']['status'],'recovering')

    async def test_dead_managed_service_cannot_claim_monitoring_is_live(self):
        self.plugin.desktop_watch_store = types.SimpleNamespace(clock=lambda:1000,allowed=lambda _:True,
            rows=lambda _:[{'thread_id':'thread','state':'watching','expires_at':2000,'turn_id':'t1'}])
        self.plugin._managed_desktop_task = types.SimpleNamespace(done=lambda:True,cancelling=lambda:False)
        self.assertFalse((await self.watch())['monitor']['accepted'])


for name in vars(base.GroupConcurrencyTests):
    if name.startswith('test_'):
        setattr(MonitorAcceptanceTests, name, None)

if __name__ == '__main__':
    unittest.main()
