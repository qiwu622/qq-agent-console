import asyncio
import types
import unittest
from unittest.mock import patch
import test_group_concurrency as base


class MonitorTests(base.GroupConcurrencyTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.plugin.config['desktop_codex_monitor_keep_awake'] = False  # status-only fault injections
        self.notices = []
        self.plugin._desktop_warning_at = {}
        self.plugin.context = types.SimpleNamespace(send_message=self.deliver)

    async def deliver(self, umo, chain):
        self.notices.append(''.join(getattr(x,'text','') for x in chain.chain))

    async def test_approval_endpoint_failure_does_not_hide_completion(self):
        calls = 0
        async def status(tid):
            nonlocal calls
            calls += 1
            if calls > 4: raise asyncio.CancelledError()
            return {'status_known':True, 'turn_id':'t1','turn_status':'completed','final_response':'done'}
        async def approvals(tid): raise RuntimeError('approval endpoint unavailable')
        self.plugin.desktop_codex_tools = types.SimpleNamespace(thread_status=status, list_pending_approvals=approvals)
        async def tick(*a): pass
        with patch.object(base.asyncio, 'sleep', tick):
            try: await self.plugin._monitor_desktop_thread('admin-umo','thread','t1')
            except asyncio.CancelledError: pass
        self.assertTrue(any('已完成' in x for x in self.notices), self.notices)
        self.assertFalse(any('断开' in x for x in self.notices), self.notices)

    async def test_qq_send_failure_is_not_reported_as_desktop_disconnect(self):
        calls = 0
        async def status(tid):
            nonlocal calls
            calls += 1
            if calls > 6: raise asyncio.CancelledError()
            return {'status_known':True,'active':calls<5,'turn_id':'t1',
                    'turn_status':'inProgress' if calls<5 else 'completed',
                    'latest_commentary':f'progress {calls}','final_response':'done'}
        async def approvals(tid): return []
        async def send(umo, text):
            if '进度' in text: raise RuntimeError('QQ send rate limited')
            self.notices.append(text)
        self.plugin._send_desktop_notice = send
        self.plugin.desktop_codex_tools = types.SimpleNamespace(thread_status=status,list_pending_approvals=approvals)
        async def tick(*a): pass
        with patch.object(base.asyncio, 'sleep', tick):
            await self.plugin._monitor_desktop_thread('admin-umo','thread','t1')
        self.assertTrue(any('已完成' in x for x in self.notices))
        self.assertFalse(any('断开' in x for x in self.notices), self.notices)

    async def test_flapping_connection_coalesces_warnings_and_recovers(self):
        now=[1000.0]
        calls=0
        async def status(tid):
            nonlocal calls
            calls+=1
            if calls>=20:
                return {'status_known':True,'turn_id':'t1','turn_status':'completed','final_response':'done'}
            if calls%6:
                raise RuntimeError('Connection reset by peer')
            return {'status_known':True,'active':True,'turn_id':'t1','turn_status':'inProgress'}
        async def approvals(tid):return []
        self.plugin.desktop_codex_tools=types.SimpleNamespace(thread_status=status,list_pending_approvals=approvals)
        async def tick(seconds):now[0]+=seconds
        with patch.object(base.time,'monotonic',lambda:now[0]),patch.object(base.asyncio,'sleep',tick):
            await self.plugin._monitor_desktop_thread('admin-umo','thread','t1')
        self.assertEqual(sum('自动重连' in x for x in self.notices),1,self.notices)
        self.assertEqual(sum('已完成' in x for x in self.notices),1,self.notices)

for name in list(vars(base.GroupConcurrencyTests)):
    if name.startswith('test_'): setattr(MonitorTests,name,None)

if __name__ == '__main__': unittest.main()
