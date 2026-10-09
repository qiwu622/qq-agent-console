import asyncio
import json
from pathlib import Path
import time
import unittest
from unittest.mock import AsyncMock

import test_group_concurrency as base


class DeploymentGuard(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    def lease(self, seconds=60):
        path = self.plugin.store.path.parent/'admin-panel/deployment-lease.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'owner':'a'*32,'issuedAt':time.time(),'expiresAt':time.time()+seconds}))
        return path

    async def test_ingress_stays_queued_and_no_default_reply_during_lease(self):
        self.plugin.config['group_live_inbox'] = True
        lease = self.lease()
        event = base.Event(1)
        await self.plugin.bridge_all_messages(event)
        self.assertTrue(event.stopped)
        self.assertEqual(self.calls, [])
        self.assertEqual(event.sent, [])
        state = self.plugin._conversation_state()
        rows = state.rows(event.unified_msg_origin)
        self.assertEqual(len(rows), 1)
        state.recover()  # Plugin restart must preserve queued work.
        self.assertEqual(state.get(rows[0]['task_id'])['status'], 'queued')
        lease.unlink()
        self.release.set()
        await self.plugin._accept_group_message(event,rows[0]['id'],rows[0]['text'],[])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(event.sent), 1)

    async def test_expired_and_overlong_lease_cannot_stall_ingress(self):
        self.lease(-1)
        self.assertFalse(self.plugin._deployment_paused())
        self.lease(601)
        self.assertFalse(self.plugin._deployment_paused())
        self.lease(60)
        self.assertTrue(self.plugin._deployment_paused())

    async def test_existing_turn_drains_but_new_message_remains_durable(self):
        self.plugin.config['group_live_inbox'] = True
        first, late = base.Event(1), base.Event(2)
        self.submit(first)
        await self.entered.wait()
        self.lease()
        await self.plugin.bridge_all_messages(late)
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(first.sent), 1)
        self.assertEqual(late.sent, [])
        self.assertEqual(len(self.plugin._conversation_state().rows(first.unified_msg_origin)),1)

    async def test_gate_recheck_defers_without_starting_or_aborting_executor(self):
        runtime = base.runtime_mod.CodexBridgeRuntime.__new__(base.runtime_mod.CodexBridgeRuntime)
        runtime.store = self.plugin.store
        runtime._request_gates = {'normal':asyncio.Semaphore(1)}
        runtime._run = AsyncMock()
        self.lease()
        with self.assertRaises(runtime.DeploymentDeferred):
            await runtime.run(chat={'umo':'one'},mode='normal')
        runtime._run.assert_not_called()
        self.assertEqual(runtime._request_gates['normal']._value,1)

    async def test_lease_arriving_after_batch_admission_restores_only_unsubmitted_rows(self):
        self.plugin.config['group_live_inbox'] = True
        async def defer(**kwargs):
            self.lease()
            raise base.runtime_mod.CodexBridgeRuntime.DeploymentDeferred()
        self.plugin.runtime.run = defer
        event = base.Event(1)
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(event.sent, [])
        rows = self.plugin._conversation_state().rows(event.unified_msg_origin)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['state'], 'queued')
        self.assertFalse(self.plugin._turn_queue.failures)


if __name__ == '__main__': unittest.main()
