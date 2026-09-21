import asyncio
import threading
import types
import unittest
import uuid
from unittest.mock import AsyncMock, patch
import test_group_concurrency as base
from test_desktop_codex_bridge import MODULE


class DisplayLeaseTests(unittest.TestCase):
    def setUp(self):
        self.calls=[]
        self.now=[100.0]
        self.manager=MODULE.DisplayAwakeLeases(
            set_state=lambda on:self.calls.append((on,threading.get_ident())),clock=lambda:self.now[0])
        self.addCleanup(self.manager.close)
        self.a,self.b=str(uuid.uuid4()),str(uuid.uuid4())

    def test_parallel_monitors_hold_display_until_last_release_on_one_worker(self):
        self.assertTrue(self.manager.update(self.a,True)['display_required'])
        self.manager.update(self.b,True)
        result=self.manager.update(self.a,False)
        self.assertTrue(result['display_required'])
        self.assertEqual(result['lease_count'],1)
        self.assertFalse(self.manager.update(self.b,False)['display_required'])
        self.assertEqual([x[0] for x in self.calls],[True,False])
        self.assertEqual(len({x[1] for x in self.calls}),1)
        self.assertNotEqual(self.calls[0][1],threading.get_ident())

    def test_lost_connection_expires_without_a_release_request(self):
        self.manager.update(self.a,True)
        self.now[0]+=181
        with self.manager._condition:
            self.manager._condition.notify_all()
            self.assertTrue(self.manager._condition.wait_for(lambda:not self.manager._awake,timeout=2))
        self.assertEqual([x[0] for x in self.calls],[True,False])

    def test_late_renewal_cannot_undo_release(self):
        self.manager.update(self.a,True)
        self.manager.update(self.a,False)
        with self.assertRaisesRegex(MODULE.BridgeError,'released'):
            self.manager.update(self.a,True)
        self.assertFalse(self.manager._awake)

    def test_shutdown_releases_and_rejects_new_leases(self):
        self.manager.update(self.a,True)
        self.manager.close()
        self.assertEqual([x[0] for x in self.calls],[True,False])
        with self.assertRaisesRegex(MODULE.BridgeError,'stopping'):
            self.manager.update(self.b,True)

    def test_windows_error_is_not_reported_as_success(self):
        def fail(on): raise OSError('power API refused')
        self.manager._set_state=fail
        with self.assertRaisesRegex(MODULE.BridgeError,'power API refused'):
            self.manager.update(self.a,True)


class MonitorLifecycleTests(base.GroupConcurrencyTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.calls=[]
        self.acquired=asyncio.Event()
        async def update(lease_id,active):
            self.calls.append((lease_id,active))
            if active:self.acquired.set()
            return {'display_required':active}
        self.plugin.desktop_codex_tools=types.SimpleNamespace(monitor_keep_awake=update)

    async def test_enabled_by_default_and_released_after_completion(self):
        async def status(*args):await self.acquired.wait()
        self.plugin._monitor_desktop_thread_status=status
        await self.plugin._monitor_desktop_thread('umo','thread')
        self.assertEqual([x[1] for x in self.calls],[True,False])
        self.assertEqual(len({x[0] for x in self.calls}),1)

    async def test_cancel_and_failure_both_release_the_lease(self):
        async def status(*args):
            await self.acquired.wait()
            await asyncio.Event().wait()
        self.plugin._monitor_desktop_thread_status=status
        task=asyncio.create_task(self.plugin._monitor_desktop_thread('umo','thread'))
        await self.acquired.wait()
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        self.assertEqual([x[1] for x in self.calls],[True,False])
        self.acquired.clear()
        async def broken(*args):
            await self.acquired.wait()
            raise RuntimeError('monitor failed')
        self.plugin._monitor_desktop_thread_status=broken
        with self.assertRaisesRegex(RuntimeError,'monitor failed'):
            await self.plugin._monitor_desktop_thread('umo','thread')
        self.assertEqual([x[1] for x in self.calls],[True,False,True,False])
        self.assertNotEqual(self.calls[0][0],self.calls[2][0])

    async def test_disabled_setting_never_changes_display(self):
        self.plugin.config['desktop_codex_monitor_keep_awake']=False
        self.plugin._monitor_desktop_thread_status=AsyncMock()
        await self.plugin._monitor_desktop_thread('umo','thread')
        self.assertEqual(self.calls,[])

    async def test_renewal_continues_while_monitor_waits_for_approval(self):
        renewed=asyncio.Event()
        original=self.plugin.desktop_codex_tools.monitor_keep_awake
        async def update(lease,active):
            result=await original(lease,active)
            if sum(x[1] for x in self.calls)>=2:renewed.set()
            return result
        self.plugin.desktop_codex_tools.monitor_keep_awake=update
        async def status(*args):await renewed.wait()
        self.plugin._monitor_desktop_thread_status=status
        real_sleep=asyncio.sleep
        async def fast_sleep(seconds):await real_sleep(0 if seconds==30 else seconds)
        with patch.object(base.asyncio,'sleep',fast_sleep):
            await asyncio.wait_for(self.plugin._monitor_desktop_thread('umo','thread'),2)
        self.assertGreaterEqual(sum(x[1] for x in self.calls),2)
        self.assertFalse(self.calls[-1][1])

for name in list(vars(base.GroupConcurrencyTests)):
    if name.startswith('test_'):setattr(MonitorLifecycleTests,name,None)

if __name__=='__main__':unittest.main()
