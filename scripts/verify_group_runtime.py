"""Inside AstrBot: real group routing + model, fake QQ sink, disposable session/DB."""
from __future__ import annotations
import asyncio
import contextvars
import importlib
import json
import os
import sys
import tempfile
import types
import uuid
from pathlib import Path

root = Path(os.environ.get('QQ_PLUGIN_ROOT','/AstrBot/data/plugins'))
for name in ('astrbot_plugin_hapi_connector','astrbot_plugin_codex_qq_bridge'):
    package = types.ModuleType(name)
    package.__path__ = [str((root if name.endswith('qq_bridge') else Path(os.environ.get('QQ_CONNECTOR_ROOT','/AstrBot/data/plugins'))) / name)]
    sys.modules[name] = package
m = importlib.import_module('astrbot_plugin_codex_qq_bridge.main')

class Event:
    def __init__(self, number, group):
        self.message_str = f'不要使用任何工具。只回复 GROUP_CHECK_{number}_OK。'
        self.message_obj = types.SimpleNamespace(message_id=str(number+70000000),message=[m.Comp.At(qq='999')],group_id=group,raw_message={})
        self.group = group
        self.sender = str(number+70000)
        self.unified_msg_origin = 'probe:GroupMessage:'+group
        self.sent = []
        self.is_at_or_wake_command = True
    def get_sender_id(self): return self.sender
    def get_sender_name(self): return self.sender
    def get_self_id(self): return '999'
    def get_group_id(self): return self.group
    def get_session_id(self): return self.group
    def get_messages(self): return self.message_obj.message
    def stop_event(self): pass
    async def send(self, chain): self.sent.append(chain)

async def main():
    config = json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text(encoding='utf-8-sig'))
    config.update(response_timeout=45, public_turn_timeout=90, queue_wait_timeout=120)
    # Optional targeted runner check; never changes production configuration.
    if os.environ.get('QQ_PROBE_MACHINE'): config['pc_machine_name'] = os.environ['QQ_PROBE_MACHINE']
    async def deny(*args): return ('deny',None)
    with tempfile.TemporaryDirectory(prefix='qq-group-check-') as tmp:
        p = object.__new__(m.CodexQQBridgePlugin)
        p.config = config
        p.store = m.BridgeStore(str(Path(tmp)/'bridge.db'))
        p._turn_queue = m.TurnQueue(config)
        p._request_tasks = set()
        p._ingest_lock = asyncio.Lock()
        p._active_events, p._active_runs, p._pending_interactions = {},{},{}
        p._public_gate = asyncio.Semaphore(2)
        p._current_umo = contextvars.ContextVar('probe-umo',default='')
        p._current_sender = contextvars.ContextVar('probe-sender',default='')
        p._load_persona = lambda: ''
        p.runtime = m.CodexBridgeRuntime(config,p.store,deny,run_context_callback=p._register_active_run)
        await p.runtime.start()
        group = str(int(uuid.uuid4().hex[:10],16))
        events = [Event(i,group) for i in (1,2)]
        try:
            await asyncio.wait_for(asyncio.gather(*(p.bridge_all_messages(e) for e in events)),190)
            for i,e in zip((1,2),events):
                messages = [c for c in e.sent if f'GROUP_CHECK_{i}_OK' in ''.join(getattr(x,'text','') for x in c.chain)]
                assert len(messages)==1, f'Unexpected result for request {i}: '+str([''.join(getattr(x,'text','') for x in c.chain) for c in e.sent])
                assert str(messages[0].chain[0].id)==e.message_obj.message_id, 'wrong reply target'
            assert not p._active_events and p._turn_queue.total==0
            print(json.dumps({'test':'real group routing + model + exact reply correlation','requests':2,'qq_messages_sent':0,'status':'PASS'}),flush=True)
        finally:
            # Delete only this probe's sessions, including ones reset during failures.
            with p.store._connect() as db:
                rows = db.execute("SELECT detail FROM audit_log WHERE action='session_spawned'").fetchall()
            for row in rows:
                sid = row['detail'].split('sid=')[1].split()[0]
                await asyncio.wait_for(p.runtime._invalidate_session(p.runtime.public_client,sid),20)
                ok, detail = await m.session_ops.delete_session(p.runtime.public_client,sid)
                assert ok, 'probe cleanup failed'
            await p.runtime.stop()

if __name__ == '__main__': asyncio.run(main())
