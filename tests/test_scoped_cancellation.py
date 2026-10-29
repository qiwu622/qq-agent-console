"""Cancellation and insertion use real ingress/storage with a captured QQ sink."""
import asyncio
import types
import unittest
from unittest.mock import patch
import test_group_concurrency as base


class ScopedCancellationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
    submit=base.GroupConcurrencyTests.submit
    drain=base.GroupConcurrencyTests.drain

    async def start(self):
        self.plugin.config['group_live_inbox']=True
        root=base.Event(1,sender='alice',text='检查服务并写报告')
        self.submit(root);await asyncio.wait_for(self.entered.wait(),2)
        return root,self.plugin._group_inboxes[root.unified_msg_origin]

    async def test_batch_ack_preserves_every_message_for_same_goal(self):
        root,inbox=await self.start();state=self.plugin._conversation_state()
        for n in (2,3):await self.plugin.bridge_all_messages(base.Event(n,sender='alice',text='补充第'+str(n)+'点'))
        rows=[inbox.items[str(n)] for n in (2,3)]
        inbox.pending_delivery=({'client':None,'session_id':'s'},'same-batch',3,rows)
        async def accepted(*a):return 'invoked'
        with patch.object(base.namespace['session_ops'],'cancel_queued_insertion',accepted,create=True):
            await self.plugin._settle_insertion(inbox)
        receipts=state.receipts(rows[0]['task_id'],'steer_accepted')
        self.assertEqual({r['detail'] for r in receipts},{str(x['row_id']) for x in rows})
        await self.drain()

    async def test_cancel_only_own_goal_and_block_late_replies_tools(self):
        root,inbox=await self.start();state=self.plugin._conversation_state();alice=inbox.items['1']['task_id']
        bob=base.Event(2,sender='bob',text='整理另一份报告')
        await self.plugin.bridge_all_messages(bob);inbox.snapshot();bob_task=inbox.items['2']['task_id']
        denied=base.Event(3,sender='bob',text='取消任务 '+alice)
        await self.plugin.bridge_all_messages(denied)
        self.assertFalse(state.cancellation(alice))
        self.assertIn('自己的',denied.sent[-1].chain[-1].text)
        command=base.Event(4,sender='alice',text='取消当前任务')
        await self.plugin.bridge_all_messages(command)
        self.assertEqual(state.get(alice)['status'],'blocked')
        self.assertIn('等待',command.sent[-1].chain[-1].text)
        self.assertFalse(self.tasks[0].done())
        with self.assertRaises(PermissionError):
            await self.plugin._group_reply(root.unified_msg_origin,inbox,dict(message_id='1',reply_id='late',kind='final',text='旧结果'))
        with self.assertRaises(PermissionError):
            await self.plugin._call_qq_tool(root.unified_msg_origin,'qq_knowledge_save',dict(qq_message_id='1',title='旧操作'))
        await self.plugin._group_reply(root.unified_msg_origin,inbox,dict(message_id='2',reply_id='bob',kind='final',text='另一份报告完成'))
        await self.drain()
        self.assertEqual(state.get(alice)['status'],'cancelled')
        self.assertEqual(state.get(bob_task)['status'],'completed')
        self.assertEqual(root.sent,[])
        self.assertEqual(len(bob.sent),1)
        self.assertEqual(len(self.calls),1)

    async def test_cancel_pending_receipt_survives_restart_and_does_not_resume(self):
        root,inbox=await self.start();state=self.plugin._conversation_state();task=inbox.items['1']['task_id']
        await self.plugin.bridge_all_messages(base.Event(2,sender='alice',text='取消任务'))
        restored=base.state_module.ConversationState(state.path)
        self.assertTrue(restored.cancellation(task))
        self.assertEqual(restored.get(task)['status'],'blocked')
        restored.mark(inbox.items['1']['row_id'],'completed')
        self.assertEqual(restored.get(task)['status'],'blocked')
        again=base.Event(3,sender='alice',text='取消任务')
        await self.plugin.bridge_all_messages(again)
        self.assertIn('等待',again.sent[-1].chain[-1].text)
        new=base.Event(4,sender='alice',text='新任务：查看另一份文件')
        await self.plugin.bridge_all_messages(new)
        self.assertNotEqual(inbox.items['4']['task_id'],task)
        await self.drain()

    async def test_unstarted_cancellation_and_external_work_boundaries(self):
        event=base.Event(10,sender='alice',text='整理报告');state=self.plugin._conversation_state()
        row=self.plugin.store.add_message(umo=event.unified_msg_origin,message_id='10',sender_id='alice',sender_name='alice',sent_at=1000,text=event.message_str,attachments=[])
        task=state.admit(row)['task_id']
        state.request_cancel(task,umo=event.unified_msg_origin,sender='alice',source='cancel-10',awaiting_terminal=False)
        self.assertEqual(state.get(task)['status'],'cancelled')
        self.assertEqual(state.rows(event.unified_msg_origin),[])
        with self.assertRaises(PermissionError):state.request_cancel(task,umo='another-window',sender='alice',source='bad',awaiting_terminal=False)
        root,inbox=await self.start();parent=inbox.items['1']['task_id']
        state.track_external(parent,'desktop','desktop-session',turn_id='external-turn')
        await self.plugin.bridge_all_messages(base.Event(11,sender='alice',text='取消任务 '+parent))
        await self.drain()
        self.assertEqual(state.get(parent)['status'],'blocked')
        self.assertIn('子任务',state.get(parent)['progress'])
        child=state.children(parent)[0]
        state.update(child['id'],status='completed',result='独立操作已核对')
        state.reconcile_parent(parent)
        self.assertEqual(state.get(parent)['status'],'cancelled')

    async def test_quote_target_and_reply_lock_race(self):
        root,inbox=await self.start();state=self.plugin._conversation_state();first=inbox.items['1']['task_id']
        await self.plugin.bridge_all_messages(base.Event(2,sender='alice',text='新任务：核对另一个项目'))
        other=inbox.items['2']['task_id']
        await inbox.reply_lock.acquire()
        cancel=asyncio.create_task(self.plugin.bridge_all_messages(base.Event(3,sender='alice',text='[引用消息(alice: 检查服务 MSG_ID:1)] 取消任务')))
        # Wait for ingestion/target resolution, then enqueue an older prepared reply.
        while not inbox.reply_lock._waiters:await asyncio.sleep(.01)
        reply=asyncio.create_task(self.plugin._group_reply(root.unified_msg_origin,inbox,dict(message_id='1',reply_id='prepared',kind='progress',text='之前生成的回复')))
        await asyncio.sleep(0);inbox.reply_lock.release()
        await cancel
        with self.assertRaises(PermissionError):await reply
        self.assertTrue(state.cancellation(first))
        self.assertFalse(state.cancellation(other))
        self.assertEqual(root.sent,[])
        await self.drain()

    async def test_cancellation_only_payload_is_steered_without_aborting_shared_run(self):
        root,inbox=await self.start();sent=[];acked=asyncio.Event()
        class Client:
            async def post(self,path,json):
                sent.append((path,json));return types.SimpleNamespace(ok=True,release=lambda:None)
        async def delivery(*args):return 'queued'
        async def steer(*args):acked.set();return 'steered'
        self.plugin._register_active_run(root.unified_msg_origin,dict(client=Client(),session_id='s',request_id='r',input_ready=True))
        with patch.object(base.namespace['session_ops'],'delivery_state',delivery,create=True),patch.object(base.namespace['session_ops'],'steer_queued_message',steer,create=True):
            await self.plugin.bridge_all_messages(base.Event(2,sender='alice',text='取消任务'))
            await asyncio.wait_for(acked.wait(),3)
            self.assertEqual(len(sent),1)
            self.assertIn('cancelled_tasks',sent[0][1]['text'])
            self.assertTrue(sent[0][0].endswith('/messages'))
            self.assertFalse(self.tasks[0].done())
            await self.drain()

    async def test_admin_private_cancel_does_not_wait_in_execution_queue(self):
        self.plugin.config['private_live_inbox']=True
        root=base.Event(20,sender='admin',group='',text='检查当前服务')
        root.unified_msg_origin='qq:FriendMessage:admin';root.get_session_id=lambda:'admin'
        self.submit(root);await asyncio.wait_for(self.entered.wait(),2)
        inbox=self.plugin._group_inboxes[root.unified_msg_origin];task=inbox.items['20']['task_id']
        cancel=base.Event(21,sender='admin',group='',text='取消')
        cancel.unified_msg_origin=root.unified_msg_origin;cancel.get_session_id=lambda:'admin'
        await asyncio.wait_for(self.plugin.bridge_all_messages(cancel),1)
        self.assertIn('已受理取消',cancel.sent[-1].chain[-1].text)
        self.assertFalse(self.tasks[0].done())
        await self.drain()
        self.assertEqual(self.plugin._conversation_state().get(task)['status'],'cancelled')
        self.assertEqual(root.sent,[])


if __name__=='__main__':unittest.main()
