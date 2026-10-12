"""Replay real terminal HAPI failures through the QQ runtime, without sending QQ."""
import asyncio
import json
import types
import time
import unittest
from unittest.mock import AsyncMock, patch

from test_bridge import CodexBridgeRuntime, runtime_mod


def event(seq, kind, data):
    return {"seq": seq, "content": {"role": "agent", "content": {"type": kind, "data": data}}}


class TransientFailureTests(unittest.IsolatedAsyncioTestCase):
    def test_old_ready_cannot_complete_later_unfinished_output(self):
        self.assertFalse(CodexBridgeRuntime._has_ready_after_reply([
            event(1,'codex',{'type':'message','message':'previous result'}),
            event(2,'event',{'type':'ready'}),
            event(3,'codex',{'type':'message','message':'new progress'})]))

    def test_heartbeat_is_not_effective_progress(self):
        self.assertFalse(CodexBridgeRuntime._has_progress([event(1,'codex',{'type':'token_count'})]))
        self.assertTrue(CodexBridgeRuntime._has_progress([event(2,'codex',{'type':'tool-call-result'})]))

    async def test_clock_only_final_has_one_correction_and_never_restarts_task(self):
        runtime=object.__new__(CodexBridgeRuntime)
        runtime.config={};runtime.store=types.SimpleNamespace(audit=lambda *a,**k:None)
        runtime.client_for_mode=lambda mode:object()
        runtime._workspace=AsyncMock(return_value='/workspace');runtime._report_progress=AsyncMock()
        runtime._publish_run_context=AsyncMock();runtime._ensure_session=AsyncMock(return_value='same')
        runtime._upload_sources=AsyncMock(return_value=[])
        runtime._wait_for_final=AsyncMock(side_effect=['2026年09月19日 17:48:14（CST，星期六）。','现在是 12:16:23。'])
        send=AsyncMock(return_value=(True,'sent'))
        with patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=[]),create=True),patch.object(runtime_mod.session_ops,'send_message',send,create=True),patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'permissionMode':'default'}),create=True),patch.object(runtime_mod.session_ops,'set_permission_mode',AsyncMock(return_value=(True,'ok')),create=True):
            with self.assertRaisesRegex(runtime_mod.CodexTurnError,'连续偏离'):
                await runtime._run(chat={'umo':'test','_user_goal':'完成任务。不要报时。'},mode='server',prompt='完成任务',upload_sources=[])
        self.assertEqual(send.await_count,2)
        self.assertIn('禁止再次执行',send.await_args.args[2])
        self.assertTrue(runtime._publish_run_context.await_args.kwargs['correction_readonly'])

    def failure(self, message, prior=None):
        with self.assertRaises(runtime_mod.CodexTurnError) as caught:
            CodexBridgeRuntime._raise_turn_failure((prior or []) + [event(4, "event", {
                "type": "message", "message": "Task failed: " + message,
            })])
        return caught.exception

    async def test_pre_execution_rate_limit_retries_same_session_after_backoff(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._request_gate = asyncio.Semaphore(1)
        runtime.store = types.SimpleNamespace(audit=lambda *a, **k: None)
        runtime.client_for_mode = lambda mode: object()
        runtime._workspace = AsyncMock(return_value="/workspace")
        runtime._report_progress = AsyncMock()
        runtime._publish_run_context = AsyncMock()
        runtime._observe = AsyncMock()
        runtime._ensure_session = AsyncMock(return_value="same-session")
        runtime._upload_sources = AsyncMock(return_value=[])
        failure = self.failure("exceeded retry limit, last status: 429 Too Many Requests")
        runtime._wait_for_final = AsyncMock(side_effect=[failure, "[[QQ_REPLY]]OK[[/QQ_REPLY]]"])
        send = AsyncMock(return_value=(True, "sent"))
        with patch.object(runtime_mod.session_ops, "fetch_messages", AsyncMock(return_value=[]), create=True), \
             patch.object(runtime_mod.session_ops, "send_message", send, create=True), \
             patch.object(runtime_mod.asyncio, "sleep", AsyncMock()) as sleep:
            result = await runtime.run(chat={"umo": "test"}, mode="server", prompt="hello", upload_sources=[])
        self.assertEqual(result.text, "OK")
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args_list[0].args[1], send.await_args_list[1].args[1])
        self.assertGreaterEqual(sleep.await_args.args[0], 30)
        retries = [call.kwargs for call in runtime._observe.await_args_list if call.kwargs.get('phase') == 'retrying']
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]['retryAttempt'], 1)
        self.assertIsInstance(retries[0]['nextRetryAt'], float)

    async def test_no_replay_after_tool_execution_or_partial_reply(self):
        for kind in ("tool-call", "tool-call-result", "message"):
            exc = self.failure("exceeded retry limit, last status: 429 Too Many Requests", [
                event(2, "codex", {"type": kind, "message": "already executed"})
            ])
            self.assertFalse(exc.retryable)

    def test_pre_execution_invalid_parameter_allows_one_history_recovery(self):
        error=json.dumps({'error':{'code':'InvalidParameter','type':'BadRequest',
                                  'param':'','message':'A parameter specified in the request is not valid'}})
        self.assertTrue(self.failure(error).incompatible_history)
        for kind in ('tool-call','tool-call-result','message'):
            self.assertFalse(self.failure(error,[event(2,'codex',{'type':kind,'message':'already executed'})]).incompatible_history)
        specific=json.dumps({'error':{'code':'InvalidParameter','type':'BadRequest','param':'model'}})
        self.assertFalse(self.failure(specific).incompatible_history)
        with self.assertRaises(runtime_mod.CodexTurnError) as caught:
            CodexBridgeRuntime._raise_turn_failure([event(9,'event',{'type':'message','message':'Task failed: '+error})],allow_retry=False)
        self.assertFalse(caught.exception.incompatible_history)

    async def test_history_recovery_uses_new_session_and_never_loops(self):
        runtime=object.__new__(CodexBridgeRuntime)
        runtime.config={}
        saved=[]
        runtime.store=types.SimpleNamespace(audit=lambda *a,**k:None,set_session=lambda *a:saved.append(a))
        runtime.client_for_mode=lambda mode:object()
        runtime._workspace=AsyncMock(return_value='/workspace');runtime._report_progress=AsyncMock()
        runtime._publish_run_context=AsyncMock();runtime._ensure_session=AsyncMock(side_effect=['old','new'])
        runtime._invalidate_session=AsyncMock(return_value=(True,'stopped'))
        runtime._upload_sources=AsyncMock(return_value=[])
        error=self.failure(json.dumps({'error':{'code':'InvalidParameter','type':'BadRequest','param':''}}))
        runtime._wait_for_final=AsyncMock(side_effect=[error,error])
        send=AsyncMock(return_value=(True,'sent'))
        with patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=[]),create=True),patch.object(runtime_mod.session_ops,'send_message',send,create=True):
            with self.assertRaises(runtime_mod.CodexTurnError):
                await runtime._run(chat={'umo':'admin','admin_session_id':'old'},mode='server',prompt='original goal',upload_sources=[])
        self.assertEqual([x.args[1] for x in send.await_args_list],['old','new'])
        # Both rejected sessions are retired, but the user request retries once.
        self.assertEqual(runtime._invalidate_session.await_count,2)
        self.assertEqual(saved,[('admin','server',None),('admin','server',None)])

    async def test_auth_and_quota_errors_are_not_retried(self):
        for message in ("unexpected status 403 Forbidden", "unexpected status 401 Unauthorized",
                        "429 Too Many Requests: insufficient_quota", "503 Service Unavailable: No available channel"):
            self.assertFalse(self.failure(message).retryable)

    async def test_unexecuted_temporary_503_is_retryable(self):
        self.assertTrue(self.failure("unexpected status 503 Service Unavailable").retryable)

    async def test_execution_flag_survives_message_pagination(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime.permission_callback = AsyncMock()
        runtime._report_progress = AsyncMock()
        pages = [
            [event(1, "codex", {"type": "tool-call", "name": "CodexBash"})],
            [event(102, "event", {"type": "message", "message": "Task failed: 429 Too Many Requests"})],
        ]
        with patch.object(runtime_mod.session_ops, "fetch_session_detail", AsyncMock(return_value={"thinking": True}), create=True), \
             patch.object(runtime_mod.session_ops, "fetch_messages", AsyncMock(side_effect=pages), create=True), \
             patch.object(runtime_mod.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(runtime_mod.CodexTurnError) as caught:
                await runtime._wait_for_final(object(), "session", 0, "server")
        self.assertFalse(caught.exception.retryable)

    async def test_september_27_trace_recovers_after_bookkeeping_events(self):
        # Live HAPI seq 1878..1882 after baseline 1877. No tool or reply ran.
        runtime=object.__new__(CodexBridgeRuntime)
        runtime.config={};runtime.permission_callback=AsyncMock();runtime._report_progress=AsyncMock()
        error=json.dumps({'error':{'code':'InvalidParameter','type':'BadRequest','param':''}})
        messages=[{'seq':1878,'content':{'role':'user','content':{'type':'text','text':'在吗？'}}},
            event(1879,'codex',{'type':'token_count'}),
            event(1880,'codex',{'type':'thread_goal_cleared'}),
            event(1881,'event',{'type':'message','message':'Task failed: '+error}),
            event(1882,'event',{'type':'ready'})]
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'active':True,'thinking':False}),create=True),patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=messages),create=True):
            with self.assertRaises(runtime_mod.CodexTurnError) as caught:
                await runtime._wait_for_final(None,'failed-session',1877,'server')
        self.assertTrue(caught.exception.incompatible_history)

    def test_metadata_is_not_execution_but_unknown_events_are_conservative(self):
        for kind in ('token_count','thread_goal_cleared','thread_goal_updated','reasoning','thinking'):
            self.assertFalse(CodexBridgeRuntime._has_execution([event(1,'codex',{'type':kind})]),kind)
        for kind in ('message','tool-call','tool-call-result','unrecognized_future_event'):
            self.assertTrue(CodexBridgeRuntime._has_execution([event(1,'codex',{'type':kind})]),kind)

    async def test_rejected_session_after_tool_is_detached_without_replay(self):
        runtime=object.__new__(CodexBridgeRuntime)
        runtime.config={};saved=[]
        runtime.store=types.SimpleNamespace(audit=lambda *a,**k:None,set_session=lambda *a:saved.append(a))
        runtime.client_for_mode=lambda mode:object()
        runtime._workspace=AsyncMock(return_value='/workspace');runtime._report_progress=AsyncMock()
        runtime._publish_run_context=AsyncMock();runtime._ensure_session=AsyncMock(return_value='poisoned')
        runtime._invalidate_session=AsyncMock(return_value=(True,'stopped'));runtime._upload_sources=AsyncMock(return_value=[])
        error=self.failure(json.dumps({'error':{'code':'InvalidParameter','type':'BadRequest','param':''}}),[event(2,'codex',{'type':'tool-call-result'})])
        runtime._wait_for_final=AsyncMock(side_effect=error)
        send=AsyncMock(return_value=(True,'sent'));chat={'umo':'admin','admin_session_id':'poisoned'}
        with patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=[]),create=True),patch.object(runtime_mod.session_ops,'send_message',send,create=True):
            with self.assertRaises(runtime_mod.CodexTurnError):
                await runtime._run(chat=chat,mode='server',prompt='original task',upload_sources=[])
        send.assert_awaited_once()
        runtime._invalidate_session.assert_awaited_once()
        self.assertIsNone(chat['admin_session_id'])
        self.assertEqual(saved,[('admin','server',None)])

    async def test_admin_and_public_have_independent_single_slots(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._request_gates = {'normal':asyncio.Semaphore(1),'admin':asyncio.Semaphore(1)}
        active = peak = 0

        async def run(**kwargs):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1

        runtime._run = run
        await asyncio.gather(runtime.run(chat={}, mode="server"), runtime.run(chat={}, mode="normal"))
        self.assertEqual(peak, 2)

    async def test_accepted_request_survives_old_queue_deadline(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._request_gate = asyncio.Semaphore(0)
        runtime._run = AsyncMock()
        runtime._invalidate_session = AsyncMock()
        pending = asyncio.create_task(runtime.run(chat={'_queue_deadline':time.monotonic()+.01},mode='normal'))
        await asyncio.sleep(.03)
        self.assertFalse(pending.done())
        runtime._run.assert_not_awaited()
        runtime._invalidate_session.assert_not_awaited()
        runtime._request_gate.release()
        await asyncio.wait_for(pending,1)
        runtime._run.assert_awaited_once()

    async def test_cancelled_public_turn_detaches_and_stops_session(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {}
        runtime._request_gate = asyncio.Semaphore(1)
        runtime.public_client = object()
        sessions = []
        runtime.store = types.SimpleNamespace(set_session=lambda *args: sessions.append(args))
        runtime._invalidate_session = AsyncMock(return_value=(True,'ok'))
        started = asyncio.Event()
        async def run(**kwargs):
            started.set()
            await asyncio.Event().wait()
        runtime._run = run
        chat = {'umo':'g','public_session_id':'old'}
        task = asyncio.create_task(runtime.run(chat=chat,mode='normal'))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertIsNone(chat['public_session_id'])
        runtime._invalidate_session.assert_awaited_once_with(runtime.public_client,'old')
        self.assertFalse(runtime._request_gate.locked())

    async def test_offline_executor_fails_before_full_inactivity_timeout(self):
        runtime = object.__new__(CodexBridgeRuntime)
        runtime.config = {'response_timeout':300}
        runtime._monotonic = iter((0,0,3,6)).__next__
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value={'active':False}),create=True), \
             patch.object(runtime_mod.session_ops,'fetch_messages',AsyncMock(return_value=[]),create=True), \
             patch.object(runtime_mod.asyncio,'sleep',AsyncMock()):
            with self.assertRaisesRegex(runtime_mod.CodexTurnError,'离线'):
                await runtime._wait_for_final(None,'offline',0,'normal')


if __name__ == "__main__":
    unittest.main()
