"""A slow desktop request must not stall other watched conversations."""
import asyncio
import unittest
import uuid
from test_desktop_watch_service import DesktopWatchTests,THREAD,UMO

SECOND='01a0de47-98b2-7eb0-8e5d-a4e17a5bcf2a'


class DesktopWatchConcurrencyTests(DesktopWatchTests):
    async def test_stalled_first_thread_does_not_block_second_thread(self):
        self.store.register(UMO,SECOND,'第二条工作')
        # Deterministic poll ordering: first request must be the stalled one.
        original=self.store.rows
        self.store.rows=lambda *a:sorted(original(*a),key=lambda r:r['thread_id']!=THREAD)
        entered,release,second=asyncio.Event(),asyncio.Event(),asyncio.Event()
        async def snapshot(thread):
            if thread==THREAD:
                entered.set();await release.wait()
            else:second.set()
            return dict(self.snapshot)
        self.desktop.thread_status.side_effect=snapshot
        actor=asyncio.create_task(self.service.tick())
        try:
            await asyncio.wait_for(entered.wait(),1)
            await asyncio.wait_for(second.wait(),0.5)
        finally:
            release.set();await asyncio.wait_for(actor,2)

    async def test_shutdown_can_release_awake_lease_while_status_is_stuck(self):
        entered=asyncio.Event()
        async def stalled(_):
            entered.set();await asyncio.Event().wait()
        self.desktop.thread_status.side_effect=stalled
        runner=asyncio.create_task(self.service.run())
        try:
            await asyncio.wait_for(entered.wait(),1)
            self.assertTrue(self.desktop.monitor_keep_awake.called)
        finally:
            runner.cancel();await asyncio.gather(runner,return_exceptions=True)
        self.assertFalse(self.desktop.monitor_keep_awake.call_args.args[1])

    async def test_hanging_qq_send_is_unknown_without_blocking_other_watch(self):
        self.store.register(UMO,SECOND,'第二条工作')
        self.service.io_timeout=.05
        async def send(umo,text):
            if '当前工作' in text:await asyncio.Event().wait()
            return 'second-receipt'
        self.transport.send.side_effect=send
        await asyncio.wait_for(self.tick(),1)
        with self.store.db() as db:
            rows=db.execute('SELECT state,receipt FROM managed_desktop_notices').fetchall()
        self.assertEqual(sorted(r['state'] for r in rows),['sending','sent'])
        await asyncio.wait_for(self.tick(130),1)
        self.assertEqual(self.transport.send.call_count,2)

    async def test_stop_during_qq_preparation_prevents_new_send(self):
        async def prepare(_):self.store.stop(UMO)
        self.transport.prepare.side_effect=prepare
        await self.tick()
        self.transport.send.assert_not_called()

    async def test_stop_during_failed_status_read_does_not_send_outage_notice(self):
        self.store.update(self.watch['id'],outage_at=800)
        async def failed(_):
            self.store.stop(UMO);raise RuntimeError('network unavailable')
        self.desktop.thread_status.side_effect=failed
        await self.tick()
        self.transport.send.assert_not_called()

    async def test_display_lease_renews_while_status_read_is_stalled(self):
        self.service.renewal_interval=.01
        entered=asyncio.Event()
        async def stalled(_):
            entered.set();await asyncio.Event().wait()
        self.desktop.thread_status.side_effect=stalled
        runner=asyncio.create_task(self.service.run())
        try:
            await asyncio.wait_for(entered.wait(),1)
            self.now[0]+=70
            async def renewed():
                while self.desktop.monitor_keep_awake.call_count<2:await asyncio.sleep(.01)
            await asyncio.wait_for(renewed(),1)
            self.assertTrue(self.desktop.monitor_keep_awake.call_args.args[1])
        finally:
            runner.cancel();await asyncio.gather(runner,return_exceptions=True)

    async def test_parallel_status_reads_are_bounded(self):
        for i in range(8):self.store.register(UMO,str(uuid.uuid4()),str(i))
        ready,release=asyncio.Event(),asyncio.Event()
        active,maximum=0,0
        async def read(_):
            nonlocal active,maximum
            active+=1;maximum=max(maximum,active)
            if active==4:ready.set()
            try:await release.wait();return dict(self.snapshot)
            finally:active-=1
        self.desktop.thread_status.side_effect=read
        runner=asyncio.create_task(self.tick())
        try:await asyncio.wait_for(ready.wait(),1)
        finally:release.set();await asyncio.wait_for(runner,2)
        self.assertEqual(maximum,4)


for name in vars(DesktopWatchTests):
    if name.startswith('test_'):setattr(DesktopWatchConcurrencyTests,name,None)

if __name__=='__main__':unittest.main()
