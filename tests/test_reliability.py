"""September 19 incidents exercised through the real ingress/runtime seams."""
import asyncio
import types
import unittest
from unittest.mock import patch

import test_group_concurrency as base


class IncidentTests(base.GroupConcurrencyTests):
    async def test_progress_and_error_reply_are_visible_on_task_ledger(self):
        self.plugin.config['group_live_inbox']=True
        event=base.Event(1,sender='alice',text='处理任务')
        self.submit(event);await asyncio.wait_for(self.entered.wait(),2)
        umo=event.unified_msg_origin
        await self.plugin._call_qq_tool(umo,'qq_group_reply',{'message_id':'1','reply_id':'progress','text':'已检查输入，正在执行。','kind':'progress'})
        state=self.plugin._conversation_state()
        task=state.list(umo)[0]
        self.assertEqual(task['status'],'running')
        self.assertEqual(task['progress'],'已检查输入，正在执行。')
        await self.plugin._call_qq_tool(umo,'qq_group_reply',{'message_id':'1','reply_id':'error','text':'工具接口断开，操作结果尚未确认。','kind':'error'})
        self.assertEqual(state.get(task['id'])['status'],'blocked')
        self.assertEqual(state.get(task['id'])['error'],'工具接口断开，操作结果尚未确认。')
        await self.drain()

    async def test_final_settles_read_supplements_but_not_unread_arrival(self):
        self.plugin.config['group_live_inbox']=True
        first=base.Event(1,sender='alice',text='请答题')
        self.submit(first);await asyncio.wait_for(self.entered.wait(),2)
        second=base.Event(2,sender='alice',text='补充第一题')
        await self.plugin.bridge_all_messages(second)
        inbox=self.plugin._group_inboxes[first.unified_msg_origin]
        inbox.snapshot()
        third=base.Event(3,sender='alice',text='补充第二题')
        await self.plugin.bridge_all_messages(third)
        await self.plugin._group_reply(first.unified_msg_origin,inbox,
            {'message_id':'2','reply_id':'answer','text':'第一题是 7。','kind':'final'})
        self.assertTrue(inbox.items['1']['proposed_final'])
        self.assertTrue(inbox.items['2']['proposed_final'])
        self.assertFalse(inbox.items['3']['proposed_final'])
        await self.drain()

    async def test_watch_backfills_early_unmentioned_image_then_accepts_late_image(self):
        self.plugin.config['group_live_inbox']=True
        first=base.Event(1,sender='alice',text='我给你几张图片，请回答')
        early=base.Event(2,sender='alice',text='第二张')
        late=base.Event(3,sender='alice',text='第三张')
        stranger=base.Event(4,sender='bob',text='与任务无关')
        for e in (early,late,stranger): e.message_obj.message=[]
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(),2)
        await self.plugin.bridge_all_messages(early)
        # An active conversation now admits same-owner supplements immediately;
        # starting an explicit watch must not duplicate that earlier admission.
        self.assertEqual(len(self.plugin._group_inboxes[first.unified_msg_origin].items),2)
        await self.plugin._call_qq_tool(first.unified_msg_origin,'qq_watch_followups',{'action':'start','message_id':'1'})
        await self.plugin.bridge_all_messages(late)
        await self.plugin.bridge_all_messages(stranger)
        inbox=self.plugin._group_inboxes[first.unified_msg_origin]
        self.assertEqual(set(inbox.items),{'1','2','3'})
        self.assertEqual(len({x['task_id'] for x in inbox.items.values()}),1)
        await self.drain()

    async def test_needs_input_keeps_task_open_and_watch_active(self):
        self.plugin.config['group_live_inbox']=True
        first=base.Event(1,sender='alice',text='我发图给你')
        self.submit(first);await asyncio.wait_for(self.entered.wait(),2)
        umo=first.unified_msg_origin
        await self.plugin._call_qq_tool(umo,'qq_watch_followups',{'action':'start','message_id':'1'})
        await self.plugin._call_qq_tool(umo,'qq_group_reply',{'message_id':'1','reply_id':'ask','text':'请发图片。','kind':'needs_input'})
        await self.drain()
        task=self.plugin._conversation_state().list(umo)[0]
        self.assertEqual(task['status'],'waiting')
        self.assertIsNotNone(self.plugin._conversation_state().active_watch(umo,'alice'))

    async def test_private_image_burst_joins_instead_of_expiring(self):
        self.plugin.config['private_live_inbox'] = True
        self.plugin._turn_queue.wait_timeout = .03
        events = [base.Event(i, sender='admin', group='', text='图片' if i < 4 else '查看上面四张图片并回答') for i in range(5)]
        for event in events:
            event.unified_msg_origin = 'qq:FriendMessage:admin'
            event.get_session_id = lambda:'admin'
            event.sources = [{'kind':'url','url':f'https://example.test/{event.message_obj.message_id}.png'}] if int(event.message_obj.message_id) < 4 else []
        with patch.object(base.namespace['file_ops'], 'extract_files_from_message', side_effect=lambda e:e.sources):
            self.submit(events[0])
            await asyncio.wait_for(self.entered.wait(), 2)
            try:
                await asyncio.wait_for(asyncio.gather(*(self.plugin.bridge_all_messages(e) for e in events[1:])), 1)
                self.assertFalse(any(e.sent for e in events[1:]), 'accepted follow-ups were rejected')
                inbox = self.plugin._group_inboxes[events[0].unified_msg_origin]
                self.assertEqual(len(inbox.items), 5)
                self.assertEqual(sum(len(x['sources']) for x in inbox.items.values()), 4)
            finally:
                await self.drain()


for name in vars(base.GroupConcurrencyTests):
    if name.startswith('test_'):
        setattr(IncidentTests, name, None)


class RuntimeIncidents(unittest.IsolatedAsyncioTestCase):
    async def test_busy_work_uses_thirty_minute_budget_not_four_minutes(self):
        runtime=object.__new__(base.runtime_mod.CodexBridgeRuntime)
        runtime.config={};runtime._request_gate=asyncio.Semaphore(1)
        budgets=[]
        class Budget:
            async def __aenter__(self):pass
            async def __aexit__(self,*args):pass
        def timeout(seconds):budgets.append(seconds);return Budget()
        async def active(**kw):return 'still making progress'
        runtime._run=active
        with patch.object(base.runtime_mod.asyncio,'timeout',timeout):
            self.assertEqual(await runtime.run(chat={},mode='normal'),'still making progress')
        self.assertEqual(budgets,[1800])

    async def test_uploads_deduplicate_bytes_without_dropping_unique_pages(self):
        runtime = object.__new__(base.runtime_mod.CodexBridgeRuntime)
        async def read(source): return source['data'], 'page.png', 'image/png'
        runtime._read_source = read
        uploaded = []
        async def post(url, json):
            uploaded.append(json)
            async def result(**kw): return {'success':True,'path':f'/tmp/page-{len(uploaded)}.png'}
            return types.SimpleNamespace(ok=True,json=result,release=lambda:None)
        sources = [{'data':bytes([page])} for page in range(4) for _ in range(2)]
        result = await runtime._upload_sources(types.SimpleNamespace(post=post), 's', sources)
        self.assertEqual(len(result),4)

    async def test_missing_required_attachment_is_not_silently_skipped(self):
        runtime = object.__new__(base.runtime_mod.CodexBridgeRuntime)
        async def read(source): raise OSError('missing file')
        runtime._read_source = read
        with self.assertRaisesRegex(Exception, '附件|attachment'):
            await runtime._upload_sources(None,'s',[{'kind':'path','path':'missing'}])


if __name__ == '__main__': unittest.main()
