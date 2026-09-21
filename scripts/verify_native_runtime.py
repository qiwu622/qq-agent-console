"""Run inside AstrBot: real models and QQ routing, isolated ledger and fake sink."""
import asyncio
import contextvars
import json
import os
from pathlib import Path
import types
import uuid

from verify_group_runtime import m,Event


async def main():
    root=Path('/AstrBot/data/temp/native-validation')
    config=json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text())
    config.update(enabled=True,group_live_inbox=True,private_live_inbox=True,task_execution_timeout=360)
    async def deny(*args):return ('deny',None)
    async def no_tools(*args):return []
    p=object.__new__(m.CodexQQBridgePlugin)
    p.config=config;p.store=m.BridgeStore(str(root/'bridge.db'))
    p._turn_queue=m.TurnQueue(config);p._request_tasks=set();p._ingest_lock=asyncio.Lock()
    p._active_events={};p._active_runs={};p._pending_interactions={};p._group_inboxes={}
    p._public_gate=asyncio.Semaphore(1);p._current_umo=contextvars.ContextVar('umo',default='')
    p._current_sender=contextvars.ContextVar('sender',default='');p._tool_event=contextvars.ContextVar('event',default=None)
    p._load_persona=lambda:'';p.qq_tool_bridge=types.SimpleNamespace(list_tools=no_tools)
    p.runtime=m.CodexBridgeRuntime(config,p.store,deny,run_context_callback=p._register_active_run)
    p.outbox_dir=root;p.outbox_host_dir=root
    first_poll=asyncio.Event()
    calls=[]
    async def call(umo,name,args):
        calls.append(name)
        if name=='qq_group_inbox' and not first_poll.is_set():
            first_poll.set();await asyncio.sleep(3)
        return await p._call_qq_tool(umo,name,args)
    server=m.ScopedContextServer(p.store,'0.0.0.0',6196,10,tool_lister=p._list_qq_tools,tool_caller=call)
    await server.start();await p.runtime.start()
    try:
        for mode in os.environ.get('QQ_NATIVE_CASES','private,insert').split(','):
            group=str(int(uuid.uuid4().hex[:10],16))
            first_poll.clear();calls.clear()
            private=mode in ('private','images')
            count=1 if mode=='private' else 4
            events=[Event(i+1,group) for i in range(count)]
            for i,event in enumerate(events):
                event.message_str=f'计算 {17+i}+25，只回复结果 {42+i} 和唯一标记 NATIVE_{i}_OK。按收件箱协议引用我的原消息回复。'
                if private:
                    event.sender=str(config['server_admin_qq']);event.group='';event.message_obj.group_id=''
                    event.message_obj.message=[]
                    event.unified_msg_origin='native-validation:FriendMessage:'+event.sender+'-'+group
                    event.get_session_id=lambda:'validation-admin'
            original_extract=m.file_ops.extract_files_from_message
            if mode=='images':
                from PIL import Image,ImageDraw,ImageFont
                for i,event in enumerate(events):
                    image=Image.new('RGB',(450,180),'white')
                    ImageDraw.Draw(image).text((20,40),['3 + 4 = ?','6 + 9 = ?','20 - 7 = ?','12 / 3 = ?'][i],font=ImageFont.load_default(size=42),fill='black')
                    path=root/f'{group}-{i}.png';image.save(path)
                    event.sender=events[0].sender
                    event.message_str='按顺序解答这四张图片，用英文逗号分隔四个答案。合并同一任务所有图片并覆盖全部消息 ID；回复中包含 FOUR_IMAGE_OK。' if i==0 else '补充图片'
                    event.message_obj.message=[m.Comp.Image(file=str(path))]
                    event.sources=[dict(kind='path',path=str(path),componentType='image')]
                m.file_ops.extract_files_from_message=lambda event:event.sources
            driver=asyncio.create_task(p.bridge_all_messages(events[0]))
            if mode=='images':
                await asyncio.sleep(.03)
                for event in events[1:]:await p.bridge_all_messages(event)
            if mode=='insert':
                wait=asyncio.create_task(first_poll.wait())
                done,_=await asyncio.wait([wait,driver],timeout=150,return_when=asyncio.FIRST_COMPLETED)
                if not first_poll.is_set():
                    wait.cancel()
                else:
                    for event in events[1:]:await p.bridge_all_messages(event)
            try:await asyncio.wait_for(driver,360)
            finally:m.file_ops.extract_files_from_message=original_extract
            if mode=='images':
                texts=[''.join(getattr(x,'text','') for x in message.chain) for event in events for message in event.sent]
                assert any('7,15,13,4' in text.replace(' ','').replace('，',',') and 'FOUR_IMAGE_OK' in text for text in texts),repr(texts)
            else:
                for i,event in enumerate(events):
                    texts=[''.join(getattr(x,'text','') for x in message.chain) for message in event.sent]
                    assert sum(f'NATIVE_{i}_OK' in text and str(42+i) in text for text in texts)==1,repr(texts)
            tasks=p._conversation_state().list(events[0].unified_msg_origin)
            assert all(task['status']=='completed' for task in tasks),[(t['status'],t['error']) for t in tasks]
            assert calls.count('qq_group_reply')>=(1 if mode=='images' else count),calls
            if mode=='images':
                assert all(not p._conversation_state().missing_attachments(task['id']) for task in tasks)
            print(json.dumps(dict(case=mode,status='PASS',actual_model=True,qq_tool_replies=calls.count('qq_group_reply'),completed_tasks=len(tasks),qq_messages_sent=0)),flush=True)
    finally:
        await server.stop();await p.runtime.stop()


if __name__=='__main__':asyncio.run(main())
