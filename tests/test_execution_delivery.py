"""Executor capability and tool-boundary regression tests; no QQ/model calls."""
import asyncio
import json
import importlib
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_group_concurrency as base
from test_bridge import load_module

delivery = load_module('astrbot_plugin_codex_qq_bridge.execution_delivery', 'execution_delivery.py')


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_request_publishes_real_readiness_and_pull_capability(self):
        native=importlib.import_module('astrbot_plugin_codex_qq_bridge.native_runtime')
        profiles=importlib.import_module('astrbot_plugin_codex_qq_bridge.runtime_profiles')
        class Response:
            status=200
            def __init__(self,data):self.data=data
            async def __aenter__(self):return self
            async def __aexit__(self,*a):pass
            async def json(self):return self.data
            async def read(self):return b''
        class Http:
            async def __aenter__(self):return self
            async def __aexit__(self,*a):pass
            def post(self,url,**kw):return Response({'status':'queued'})
            def get(self,*a,**kw):return Response({'status':'completed','terminal':True,'text':'done'})
        with tempfile.TemporaryDirectory() as directory:
            panel=Path(directory)/'admin-panel';panel.mkdir()
            (panel/'native-connection.json').write_text(json.dumps({'endpoint':'http://broker','token':'private'}))
            for harness in ('claude-code','deepseek-harness'):
                runtime=types.SimpleNamespace(store=types.SimpleNamespace(path=Path(directory)/'bridge.db',audit=Mock()),
                    _panel_profile=types.SimpleNamespace(get=lambda:{'harnessId':harness}),
                    _publish_run_context=AsyncMock(),_observe=AsyncMock(),_observed_profile=lambda:{},
                    parse_output=lambda *a:types.SimpleNamespace(images=[],files=[]))
                with patch.object(native.aiohttp,'ClientSession',return_value=Http(),create=True), \
                     patch.object(native.aiohttp,'ClientTimeout',Mock(),create=True), \
                     patch.object(native.asyncio,'sleep',new=AsyncMock()), \
                     patch.object(profiles,'acknowledge_profile'):
                    result=await native._run_once(runtime,chat={'umo':'g','_context_token':'scoped'},
                        mode='normal',prompt='task',upload_sources=[])
                first,accepted=runtime._publish_run_context.await_args_list
                self.assertFalse(first.kwargs['input_ready'])
                self.assertTrue(accepted.kwargs['input_ready'])
                self.assertEqual(accepted.kwargs['insertion_mode'],'tool_boundary')
                self.assertEqual(first.kwargs['request_id'],accepted.kwargs['request_id'])
                self.assertEqual(result.turn_id,accepted.kwargs['request_id'])

    async def test_enqueue_is_not_acceptance_and_uncertain_steer_is_not_repeated(self):
        response=types.SimpleNamespace(ok=True,release=Mock())
        client=types.SimpleNamespace(post=AsyncMock(return_value=response))
        ops=types.SimpleNamespace(delivery_state=AsyncMock(return_value='queued'),
            steer_queued_message=AsyncMock(return_value='indeterminate'),
            cancel_queued_insertion=AsyncMock(return_value='invoked'))
        transport=delivery.TurnDelivery(dict(client=client,session_id='s',request_id='r'),ops)
        await transport.submit({'text':'new','localId':'id','deliveryMode':'steer'})
        response.release.assert_called_once()
        self.assertEqual(await transport.poll('id'),('queued',True))
        self.assertEqual(await transport.poll('id',True),('queued',True))
        ops.steer_queued_message.assert_awaited_once_with(client,'s','id')
        self.assertEqual(await transport.settle('id'),'invoked')

    async def test_native_capability_never_sends_fake_hapi_input(self):
        for harness in ('claude-code','deepseek-harness'):
            client=types.SimpleNamespace(post=AsyncMock())
            transport=delivery.TurnDelivery(dict(client=client,session_id='native:n',harness=harness,
                insertion_mode='steer'),Mock())
            self.assertFalse(transport.can_steer)
            with self.assertRaises(RuntimeError):await transport.submit({})
            self.assertEqual(await transport.poll('id'),('unsupported',False))
            self.assertEqual(await transport.settle('id'),'indeterminate')
            client.post.assert_not_awaited()

    async def test_native_push_delegates_without_touching_hapi(self):
        native=types.SimpleNamespace(submit=AsyncMock(),poll=AsyncMock(return_value=('invoked',False)),
            settle=AsyncMock(return_value='invoked'))
        transport=delivery.TurnDelivery(dict(session_id='native:n',harness='deepseek-harness',
            input_transport=native,insertion_mode='native_steer'),Mock())
        self.assertTrue(transport.can_steer)
        await transport.submit({'localId':'one'})
        self.assertEqual(await transport.poll('one'),('invoked',False))
        self.assertEqual(await transport.settle('one'),'invoked')
        native.submit.assert_awaited_once_with({'localId':'one'})

    def test_turn_identity_includes_session_and_request(self):
        run=dict(session_id='s',request_id='r')
        self.assertTrue(delivery.same_turn(run,dict(run,baseline=42)))
        self.assertFalse(delivery.same_turn(run,dict(run,request_id='new')))
        self.assertFalse(delivery.same_turn(run,dict(run,session_id='new')))


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
    submit=base.GroupConcurrencyTests.submit
    drain=base.GroupConcurrencyTests.drain

    async def prepare(self):
        self.plugin.config['group_live_inbox']=True
        event=base.Event('first',sender='alice',text='检查服务')
        self.submit(event)
        await asyncio.wait_for(self.entered.wait(),3)
        self.umo=event.unified_msg_origin
        self.inbox=self.plugin._group_inboxes[self.umo]
        self.plugin._register_active_run(self.umo,dict(client=None,session_id='native:test',
            request_id='test',harness='deepseek-harness',input_ready=True,insertion_mode='tool_boundary'))
        return event

    async def late(self,number='second',group='123'):
        event=base.Event(number,sender='alice',group=group,text='先告诉我进度')
        await self.plugin.bridge_all_messages(event)
        return event

    async def test_arrival_during_tool_is_returned_in_same_turn_without_consuming(self):
        await self.prepare()
        started,release=asyncio.Event(),asyncio.Event()
        original={'text':'original result','image_urls':['image'],'image_attachments':[{'id':'a'}]}
        async def slow(*a):
            started.set();await release.wait();return original
        self.plugin._execute_qq_tool=slow
        task=asyncio.create_task(self.plugin._call_qq_tool(self.umo,'test_tool',{}))
        await started.wait();await self.late();release.set()
        result=await task
        self.assertEqual(result['live_conversation']['message_ids'],['second'])
        self.assertFalse(result['live_conversation']['consumed'])
        self.assertFalse(self.inbox.items['second']['seen'])
        self.assertNotIn('live_conversation',original)
        self.assertEqual(result['image_attachments'],original['image_attachments'])
        self.assertEqual(result['text'],'original result')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.inbox.items['first']['task_id'],self.inbox.items['second']['task_id'])
        await self.drain()

    async def test_native_pump_sleeps_until_change_and_does_not_claim_steer(self):
        await self.prepare();await self.late()
        await asyncio.sleep(1.1)
        self.assertFalse(self.inbox.changed.is_set())
        self.assertIsNone(getattr(self.inbox,'pending_delivery',None))
        self.assertFalse(self.inbox.items['second']['seen'])
        self.assertFalse(any(r['kind']=='steer_accepted' for r in self.plugin._conversation_state().task_context(
            self.inbox.items['first']['task_id'])['receipts']))
        await self.drain()

    async def test_native_push_is_consumed_during_existing_goal_without_new_run(self):
        await self.prepare()
        pushed=asyncio.Event()
        async def submit(payload):pushed.set()
        transport=types.SimpleNamespace(submit=submit,poll=AsyncMock(return_value=('invoked',False)),
            settle=AsyncMock(return_value='invoked'))
        self.plugin._active_runs[self.umo].update(insertion_mode='native_steer',input_transport=transport)
        late=await self.late()
        await asyncio.wait_for(pushed.wait(),3)
        for _ in range(50):
            if self.inbox.items['second']['seen']:break
            await asyncio.sleep(.02)
        self.assertTrue(self.inbox.items['second']['seen'])
        self.assertFalse(self.tasks[0].done())
        self.assertEqual(len(self.calls),1)
        item=self.inbox.items['second'];state=self.plugin._conversation_state()
        self.assertEqual(item['task_id'],self.inbox.items['first']['task_id'])
        self.assertTrue(any(r['kind']=='steer_accepted' and r['detail']==str(item['row_id']) for r in state.receipts(item['task_id'])))
        await self.plugin._call_qq_tool(self.umo,'qq_group_reply',dict(message_id='second',reply_id='live',kind='progress',text='已按补充调整当前计划。'))
        self.assertEqual(late.sent[0].chain[-1].text,'已按补充调整当前计划。')
        self.assertFalse(self.tasks[0].done())
        await self.drain()

    async def test_restart_does_not_replay_a_dispatched_but_unconfirmed_followup(self):
        await self.prepare();await self.late()
        state=self.plugin._conversation_state();item=self.inbox.items['second']
        state.receipt(item['task_id'],'steer_submitted','lost',str(item['row_id']))
        state.recover()
        self.assertEqual(state.item(item['row_id'])['state'],'blocked')
        self.assertIn('未确认',state.item(item['row_id'])['error'])
        # A positively withdrawn, unconsumed message remains schedulable.
        state.receipt(item['task_id'],'steer_cancelled','lost',str(item['row_id']))
        state.mark(item['row_id'],'queued');state.recover()
        self.assertEqual(state.item(item['row_id'])['state'],'queued')
        await self.drain()

    async def test_internal_turn_replacement_keeps_pump_and_unconsumed_guidance(self):
        await self.prepare();old_sent=asyncio.Event();new_sent=asyncio.Event();payloads=[]
        async def old_submit(payload):old_sent.set()
        async def new_submit(payload):payloads.append(payload);new_sent.set()
        old=types.SimpleNamespace(submit=old_submit,poll=AsyncMock(return_value=('queued',False)),settle=AsyncMock(return_value='cancelled'))
        new=types.SimpleNamespace(submit=new_submit,poll=AsyncMock(return_value=('invoked',False)),settle=AsyncMock(return_value='invoked'))
        self.plugin._active_runs[self.umo].update(insertion_mode='native_steer',input_transport=old)
        await self.late();await asyncio.wait_for(old_sent.wait(),3)
        self.plugin._active_runs[self.umo].update(request_id='correction',session_id='native:correction',input_transport=new)
        await self.late('third')
        await asyncio.wait_for(new_sent.wait(),4)
        self.assertEqual(old.settle.await_count,1)
        self.assertIn('second',payloads[0]['text']);self.assertIn('third',payloads[0]['text'])
        self.assertEqual(len(self.calls),1)
        await self.drain()

    async def test_cancellation_notice_requires_actual_inbox_read_for_acceptance(self):
        await self.prepare()
        state=self.plugin._conversation_state();item=self.inbox.items['first']
        state.request_cancel(item['task_id'],umo=self.umo,sender=item['sender_id'],source='stop',awaiting_terminal=True)
        self.inbox.cancel_goal(item['task_id'],item['sender_id'])
        execute=self.plugin._execute_qq_tool
        self.plugin._execute_qq_tool=AsyncMock(return_value={'text':'old operation finished'})
        result=await self.plugin._call_qq_tool(self.umo,'test_tool',{})
        self.assertEqual(result['live_conversation']['cancelled_task_ids'],[item['task_id']])
        self.assertFalse(any(r['kind']=='cancel_accepted' for r in state.task_context(item['task_id'])['receipts']))
        self.plugin._execute_qq_tool=execute
        result=await self.plugin._call_qq_tool(self.umo,'qq_group_inbox',{})
        self.assertNotIn('live_conversation',result)
        self.assertEqual(len(json.loads(result['text'])['cancelled_tasks']),1)
        self.assertTrue(any(r['kind']=='cancel_accepted' for r in state.task_context(item['task_id'])['receipts']))
        self.assertFalse(state.cancellation(item['task_id'])['confirmed'])
        await self.drain()

    async def test_late_tool_result_cannot_attach_new_turn_context(self):
        await self.prepare()
        async def changed(*a):
            await self.late()
            self.plugin._active_runs[self.umo]['request_id']='replacement'
            return {'text':'old'}
        self.plugin._execute_qq_tool=changed
        self.assertEqual(await self.plugin._call_qq_tool(self.umo,'test_tool',{}),{'text':'old'})
        await self.drain()

    async def test_unread_other_window_does_not_create_notice(self):
        await self.prepare()
        other=base.group_module.GroupInbox(self.plugin._conversation_state(),'other')
        self.plugin._group_inboxes['other']=other
        event=base.Event('other',group='other',text='private information in another group')
        event.unified_msg_origin='other'
        row=self.plugin.store.add_message(umo='other',message_id='other',sender_id=event.sender,
            sender_name=event.sender,sent_at=1000,text=event.message_str,attachments=[])
        other.add(event,row,event.message_str,[])
        original={'text':'unchanged'}
        self.plugin._execute_qq_tool=AsyncMock(return_value=original)
        self.assertIs(await self.plugin._call_qq_tool(self.umo,'test_tool',{}),original)
        self.assertFalse(other.items['other']['seen'])
        self.assertEqual(len(self.calls),1)
        await self.drain()


if __name__=='__main__':unittest.main()
