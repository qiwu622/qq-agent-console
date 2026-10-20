"""Exercise the actual insertion pump: enqueue acceptance is not turn steering."""
import asyncio
import json
import types
import unittest
from unittest.mock import patch
import test_group_concurrency as base


class LiveSteeringTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    async def test_round_end_only_requeues_confirmed_cancelled_insertions(self):
        for result in ['cancelled','invoked','indeterminate']:
            event=base.Event('late-'+result)
            row=self.plugin.store.add_message(umo=event.unified_msg_origin,message_id=event.message_obj.message_id,
                sender_id=event.sender,sender_name=event.sender,sent_at=1000,text=event.message_str,attachments=[])
            state=self.plugin._conversation_state()
            inbox=base.group_module.GroupInbox(state,event.unified_msg_origin)
            inbox.add(event,row,event.message_str,[])
            item=next(iter(inbox.items.values()))
            inbox.pending_delivery=({'client':None,'session_id':'s'},'local',1,[item])
            async def cancel(*a):return result
            with patch.object(base.namespace['session_ops'],'cancel_queued_insertion',cancel,create=True):
                await self.plugin._settle_insertion(inbox)
            self.assertEqual(item['seen'],result!='cancelled')
            self.assertIsNone(inbox.pending_delivery)
            if result=='indeterminate':self.assertIn('未确认',item['error'])

    async def test_resume_preflight_does_not_resubmit_pending_approval(self):
        event=base.Event(1,sender='admin',group='',text='继续')
        event.unified_msg_origin='qq:FriendMessage:admin'
        row=self.plugin.store.add_message(umo=event.unified_msg_origin,message_id='1',sender_id='admin',
            sender_name='admin',sent_at=1000,text='检查服务',attachments=[])
        state=self.plugin._conversation_state();task=state.admit(row)['task_id']
        state.update(task,error='旧会话等待审批',session_id='s',mode='server')
        async def detail(*a):return {'thinking':True,'agentState':{'requests':{'r':{}}}}
        with patch.object(base.namespace['session_ops'],'fetch_session_detail',detail,create=True):
            self.assertFalse(await self.plugin._resume_preflight(event,row))
        self.assertEqual(self.calls,[])
        self.assertIn('审批',event.sent[0].chain[-1].text)
        self.assertEqual(state.get(task)['status'],'blocked')

    async def test_private_message_is_answered_before_original_run_finishes(self):
        self.plugin.config['private_live_inbox'] = True
        events = [base.Event(1,sender='admin',group='',text='检查服务并写报告'),
                  base.Event(2,sender='admin',group='',text='好无聊')]
        for e in events:
            e.unified_msg_origin='qq:FriendMessage:admin'
            e.get_session_id=lambda:'admin'
        sent = []; steered = asyncio.Event()
        class Client:
            async def post(inner,path,json):
                sent.append((path,json))
                return types.SimpleNamespace(ok=True,release=lambda:None)
        async def delivery(*a):return 'queued'
        async def steer(*a):
            steered.set()
            return 'steered'
        with patch.object(base.namespace['session_ops'],'delivery_state',delivery,create=True), \
             patch.object(base.namespace['session_ops'],'steer_queued_message',steer,create=True):
            self.submit(events[0]);await asyncio.wait_for(self.entered.wait(),3)
            self.plugin._register_active_run(events[0].unified_msg_origin,
                dict(client=Client(),session_id='s',request_id='r',input_ready=True))
            await self.plugin.bridge_all_messages(events[1])
            await asyncio.wait_for(steered.wait(),4)
            self.assertEqual(len(self.calls),1)
            self.assertIn('好无聊',sent[0][1]['text'])
            self.assertFalse(self.tasks[0].done())
            await self.plugin._call_qq_tool(events[0].unified_msg_origin,'qq_group_reply',
                dict(message_id='2',reply_id='chat-2',kind='final',text='我陪你聊会儿。'))
            self.assertEqual(events[1].sent[0].chain[-1].text,'我陪你聊会儿。')
            self.assertFalse(self.tasks[0].done())
            await self.drain()


if __name__ == '__main__':
    unittest.main()
