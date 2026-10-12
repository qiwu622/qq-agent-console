"""AstrBot import/runtime acceptance with simulated model and QQ, disposable SQLite.

Run inside the AstrBot container. QQ_PLUGIN_ROOT may point to a staged plugin
copy. This never starts a model client, sends QQ messages, or opens the live DB.
"""
import asyncio
import contextvars
import json
import tempfile
import types
from pathlib import Path

from verify_group_runtime import m, Event


async def check_case(case):
    config=json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text(encoding='utf-8-sig'))
    config.update(group_live_inbox=True,private_live_inbox=True)
    with tempfile.TemporaryDirectory(prefix='qq-reply-isolation-') as temp:
        p=object.__new__(m.CodexQQBridgePlugin)
        p.config=config;p.store=m.BridgeStore(str(Path(temp)/'bridge.db'))
        p._turn_queue=m.TurnQueue(config);p._request_tasks=set();p._ingest_lock=asyncio.Lock()
        p._active_events={};p._active_runs={};p._pending_interactions={};p._group_inboxes={}
        p._public_gate=asyncio.Semaphore(1)
        p._current_umo=contextvars.ContextVar('umo',default='')
        p._current_sender=contextvars.ContextVar('sender',default='')
        p._load_persona=lambda:''
        async def no_tools(*args):return []
        p.qq_tool_bridge=types.SimpleNamespace(list_tools=no_tools)
        private=case in ('private_receipt_lost','pc_admin_receipt_lost')
        events=[Event(i,'isolation-'+case) for i in range(1,2 if private else 4)]
        for event in events:event.message_str='计算并回答题目'
        if private:
            event=events[0];event.sender=str(config['server_admin_qq'])
            event.group='';event.message_obj.group_id='';event.message_obj.message=[]
            event.unified_msg_origin='probe:FriendMessage:'+event.sender
            event.get_session_id=lambda:'reply-isolation-private'
        if case=='pc_admin_receipt_lost':
            p.store.ensure_chat(events[0].unified_msg_origin,'private',events[0].sender)
            p.store.set_mode(events[0].unified_msg_origin,'pc_admin')
            legacy=p.store.create_admin_task(events[0].unified_msg_origin,'isolated','calculation','simulated')
            p._ensure_admin_context=lambda *args:(object(),legacy)
            p._project_payload=lambda *args:{}
            p._build_prompt=lambda *args:'isolated goal'
        failed=events[1] if case=='middle_answer_rejected' else events[0]
        attempts=[]
        if case!='middle_answer_rejected':
            async def lost(chain):
                attempts.append(chain);failed.sent.append(chain)
                raise TimeoutError('simulated QQ receipt loss')
            failed.send=lost
        entered,release=asyncio.Event(),asyncio.Event();calls=[]
        async def run(**kwargs):
            calls.append(1);entered.set();await release.wait()
            kwargs['chat']['_group_inbox'].snapshot()
            text=''.join('[[QQ_MESSAGE:'+e.message_obj.message_id+']]'+('12:30' if case=='middle_answer_rejected' and e is failed else 'answer-'+e.sender)+'[[/QQ_MESSAGE]]' for e in events)
            if private:text='391'
            result=m.CodexBridgeRuntime.parse_output(text,'/workspace')
            result.terminal=True;result.turn_id='isolated-terminal';result.session_id='simulated'
            return result
        def forbid_client(*args):raise AssertionError('network client must not be used')
        p.runtime=types.SimpleNamespace(run=run,client_for_mode=forbid_client)
        driver=asyncio.create_task(p.bridge_all_messages(events[0]))
        try:
            await asyncio.wait_for(entered.wait(),10)
            for event in events[1:]:await p.bridge_all_messages(event)
            release.set();await asyncio.wait_for(driver,20)
            state=p._conversation_state();tasks={t['owner']:t for t in state.list(events[0].unified_msg_origin)}
            assert len(calls)==1 and tasks[failed.sender]['status']=='blocked'
            if case=='pc_admin_receipt_lost':assert p.store.get_admin_task(legacy['id'])['status']=='waiting'
            if case!='middle_answer_rejected':assert len(attempts)==1
            for event in events:
                if event is failed:continue
                assert len(event.sent)==1
                assert ''.join(getattr(c,'text','') for c in event.sent[0].chain)=='answer-'+event.sender
                assert str(event.sent[0].chain[0].id)==event.message_obj.message_id
                assert tasks[event.sender]['status']=='completed'
                assert state.receipts(tasks[event.sender]['id'],'terminal')
            assert not p._active_events and not p._group_inboxes and p._turn_queue.total==0
            print(json.dumps({'case':case,'passed':True,'realModelCalls':0,'QQSends':0,'runtimeCalls':len(calls),'tasks':len(tasks)}),flush=True)
        finally:
            if not driver.done():driver.cancel();await asyncio.gather(driver,return_exceptions=True)


async def main():
    for case in ('group_receipt_lost','middle_answer_rejected','private_receipt_lost','pc_admin_receipt_lost'):
        await check_case(case)


if __name__=='__main__':asyncio.run(main())
