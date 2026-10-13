"""Plugin initialization restores opted-in watches using fake desktop and QQ I/O."""
import asyncio
import types
import unittest
from unittest.mock import AsyncMock, patch

import test_group_concurrency as base
from test_desktop_watch_service import module, THREAD


class DesktopWatchLifecycleTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown

    async def test_plugin_restores_watch_and_releases_display_on_shutdown(self):
        p = self.plugin
        store = module.DesktopWatchStore(p.store.path,'admin')
        registered = store.register('qq:FriendMessage:admin',THREAD,'已登记工作')
        desktop = p.desktop_codex_tools = types.SimpleNamespace(
            thread_status=AsyncMock(return_value={'active':True,'status_known':True,'turn_id':'t1','latest_commentary':'正在验证'}),
            monitor_keep_awake=AsyncMock())
        transport = types.SimpleNamespace(prepare=AsyncMock(),send=AsyncMock(return_value='mock-receipt'),lookup=AsyncMock())
        async def idle(*args, **kwargs):
            await asyncio.Event().wait()
        p.runtime.start = AsyncMock(); p.runtime.stop = AsyncMock()
        p.context_server = types.SimpleNamespace(start=AsyncMock(),stop=AsyncMock())
        p.context = object()
        p._desktop_monitors, p._desktop_monitor_turns = {},{}
        p._maintain_conversations = idle
        names = dict(DesktopWatchStore=module.DesktopWatchStore,DesktopWatchService=module.DesktopWatchService,
            OneBotTimetableTransport=lambda _:transport,TimetableScheduler=lambda *a,**kw:types.SimpleNamespace(run=idle))
        with patch.dict(p.initialize.__globals__,names):
            try:
                await p.initialize()
                for _ in range(30):
                    if transport.send.called:break
                    await asyncio.sleep(0.01)
                self.assertEqual(p.desktop_watch_store.rows()[0]['id'],registered['id'])
                self.assertFalse(p._managed_desktop_task.done())
                transport.send.assert_awaited_once()
            finally:
                await p.terminate()
        self.assertTrue(p._managed_desktop_task.done())
        self.assertFalse(desktop.monitor_keep_awake.call_args.args[1])
        self.assertEqual(store.rows()[0]['state'],'watching')
        p.runtime.stop.assert_awaited_once()


if __name__=='__main__':unittest.main()
