import types
import unittest
from unittest.mock import AsyncMock, patch
from test_transient_failure import CodexBridgeRuntime, runtime_mod, event


class FinalReplyRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_without_text_does_not_wait_for_inactivity_timeout(self):
        runtime=object.__new__(CodexBridgeRuntime)
        runtime.config={'response_timeout':30}
        runtime._observe=AsyncMock();runtime._observe_messages=AsyncMock()
        runtime._report_progress=AsyncMock()
        runtime._monotonic=iter([0,1,31]).__next__
        messages=[event(1,'codex',{'type':'tool-call-result'}),event(2,'event',{'type':'ready'})]
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'thinking':False,'active':True}),create=True), \
             patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=messages),create=True), \
             patch.object(runtime_mod.asyncio,'sleep',AsyncMock()):
            self.assertEqual(await runtime._wait_for_final(None,'session',0,'server'),'')

    async def test_unanswered_insert_gets_one_readonly_finalization_without_operation_replay(self):
        runtime=object.__new__(CodexBridgeRuntime);runtime.config={}
        runtime.store=types.SimpleNamespace(audit=lambda *a,**k:None)
        runtime.client_for_mode=lambda mode:object()
        for name,value in [('_workspace','/workspace'),('_ensure_session','same'),('_upload_sources',[])]:
            setattr(runtime,name,AsyncMock(return_value=value))
        runtime._report_progress=AsyncMock();runtime._publish_run_context=AsyncMock()
        runtime._wait_for_final=AsyncMock(side_effect=['[[QQ_MESSAGE:1]]第一项结果。[[/QQ_MESSAGE]]','[[QQ_REPLY]][[QQ_MESSAGE:2]]收到补充。[[/QQ_MESSAGE]][[/QQ_REPLY]]'])
        inbox=types.SimpleNamespace(items={'1':dict(message_id='1',text='first',task_id='a',seen=True,done=False,proposed_final=False,status='running'),
                                         '2':dict(message_id='2',text='second',task_id='b',seen=True,done=False,proposed_final=False,status='running')})
        send=AsyncMock(return_value=(True,'ok'))
        with patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=[]),create=True), \
             patch.object(runtime_mod.session_ops,'send_message',send,create=True), \
             patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'thinking':False}),create=True), \
             patch.object(runtime_mod.session_ops,'set_permission_mode',AsyncMock(return_value=(True,'ok')),create=True):
            result=await runtime._run(chat={'umo':'a','_group_inbox':inbox},mode='server',prompt='original',upload_sources=[])
        self.assertEqual(send.await_count,2)
        self.assertIn('禁止再次执行',send.await_args.args[2])
        self.assertTrue(runtime._publish_run_context.await_args.kwargs['correction_readonly'])
        self.assertIn('QQ_MESSAGE:2',result.text)
        self.assertIn('QQ_MESSAGE:1',result.text)

    def test_unseen_arrival_and_settled_reply_do_not_trigger_recovery(self):
        inbox=types.SimpleNamespace(items={'a':dict(message_id='a',task_id='t',seen=True,done=False,proposed_final=True,status='running'),
                                         'b':dict(message_id='b',task_id='q',seen=False,done=False,proposed_final=False,status='queued')})
        self.assertEqual(CodexBridgeRuntime._unanswered_final(inbox,'GROUP_DONE'),[])


if __name__=='__main__':unittest.main()
