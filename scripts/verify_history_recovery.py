"""Inside AstrBot: replay an explicitly retired bad session, then recover once.

The source session must no longer be bound to any chat. Both sessions are put
in read-only mode; no QQ event or send endpoint is supplied. Old history stays
archived, while only the disposable replacement is cleaned up.
"""
import asyncio
import importlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import types

for name in ('astrbot_plugin_hapi_connector','astrbot_plugin_codex_qq_bridge'):
    package=types.ModuleType(name)
    package.__path__=[str(Path('/AstrBot/data/plugins')/name)]
    sys.modules[name]=package
runtime_mod=importlib.import_module('astrbot_plugin_codex_qq_bridge.bridge_runtime')
store_mod=importlib.import_module('astrbot_plugin_codex_qq_bridge.store')


async def main():
    old=sys.argv[1]
    data=Path('/AstrBot/data/plugin_data/astrbot_plugin_codex_qq_bridge')
    with sqlite3.connect(data/'bridge.db') as db:
        assert not db.execute('SELECT 1 FROM chats WHERE admin_session_id=? OR public_session_id=?',(old,old)).fetchone(),'Source session still bound to a chat'
        assert not db.execute("SELECT 1 FROM tracked_tasks WHERE session_id=? AND status IN ('running','queued')",(old,)).fetchone(),'Source session has active work'
    config=json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text())
    config.update(admin_workspace='/root/data/tmp/history-recovery-validation',auto_approve_admin=False,task_execution_timeout=300)
    async def deny(*args,**kwargs):return ('deny',None)
    with tempfile.TemporaryDirectory(prefix='qq-recovery-') as folder:
        path=Path(folder);(path/'admin-panel').mkdir()
        shutil.copyfile(data/'admin-panel/runtime-profiles.json',path/'admin-panel/runtime-profiles.json')
        store=store_mod.BridgeStore(str(path/'bridge.db'))
        chat=store.ensure_chat('recovery-validation:FriendMessage:0','private','0')
        store.set_session(chat['umo'],'server',old);chat['admin_session_id']=old
        runtime=runtime_mod.CodexBridgeRuntime(config,store,deny)
        await runtime.start()
        original=runtime._ensure_session
        async def readonly(*args,**kwargs):
            sid=await original(*args,**kwargs)
            ok,_=await runtime_mod.session_ops.set_permission_mode(runtime.admin_client,sid,'read-only')
            assert ok,'Cannot establish read-only test'
            return sid
        runtime._ensure_session=readonly
        try:
            detail=await runtime_mod.session_ops.fetch_session_detail(runtime.admin_client,old)
            assert not detail.get('thinking'),'Source session is busy'
            result=await asyncio.wait_for(runtime.run(chat=chat,mode='server',
                prompt='This is a read-only connection recovery test. Ignore earlier unfinished requests for this test only. Do not use any tools, send QQ messages, access files, or perform external operations. Reply exactly [[QQ_REPLY]]HISTORY_RECOVERY_OK[[/QQ_REPLY]].',upload_sources=[]),240)
            with store._connect() as db:
                resets=db.execute("SELECT count(*) FROM audit_log WHERE action='session_history_reset'").fetchone()[0]
            assert result.terminal and result.text=='HISTORY_RECOVERY_OK'
            assert resets==1 and result.session_id!=old,'Did not reproduce the old failure and recover exactly once'
            print(json.dumps({'status':'PASS','oldFailureReproduced':True,'historyResets':resets,'replacementCompleted':True,'QQSends':0}),flush=True)
        finally:
            sid=store.get_chat(chat['umo']).get('admin_session_id')
            if sid and sid!=old:
                ok,_=await runtime._invalidate_session(runtime.admin_client,sid)
                print(json.dumps({'disposableSessionCleaned':ok}),flush=True)
            await runtime.stop()


if __name__=='__main__':asyncio.run(main())
