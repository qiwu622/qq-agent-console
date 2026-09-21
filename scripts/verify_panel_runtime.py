"""Inside AstrBot: isolated real Codex turn, production profile copy, no QQ sends."""
import asyncio
import importlib
import json
import shutil
import sys
import tempfile
import types
from pathlib import Path

for name in ('astrbot_plugin_hapi_connector','astrbot_plugin_codex_qq_bridge'):
    package=types.ModuleType(name);package.__path__=[str(Path('/AstrBot/data/plugins')/name)]
    sys.modules[name]=package
runtime_module=importlib.import_module('astrbot_plugin_codex_qq_bridge.bridge_runtime')
store_module=importlib.import_module('astrbot_plugin_codex_qq_bridge.store')

async def main():
    config=json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text())
    config.update(admin_workspace='/root/data/tmp/panel-runtime-verification',auto_approve_admin=False,task_execution_timeout=300)
    async def deny(*args,**kwargs):return ('deny',None)
    with tempfile.TemporaryDirectory(prefix='panel-runtime-') as temporary:
        directory=Path(temporary);(directory/'admin-panel').mkdir()
        shutil.copyfile('/AstrBot/data/plugin_data/astrbot_plugin_codex_qq_bridge/admin-panel/runtime-profiles.json',directory/'admin-panel/runtime-profiles.json')
        store=store_module.BridgeStore(str(directory/'bridge.db'))
        chat=store.ensure_chat('panel-validation:FriendMessage:0','private','0')
        runtime=runtime_module.CodexBridgeRuntime(config,store,deny)
        await runtime.start()
        try:
            result=await asyncio.wait_for(runtime.run(chat=chat,mode='server',prompt='This is an isolated configuration smoke test. Do not call any tools or access files. Reply exactly: [[QQ_REPLY]]PANEL_RUNTIME_OK[[/QQ_REPLY]]',upload_sources=[]),200)
            detail=await runtime_module.session_ops.fetch_session_detail(runtime.admin_client,result.session_id)
            ack_path=directory/'admin-panel/applied-admin.json'
            ack=json.loads(ack_path.read_text()) if ack_path.exists() else {}
            assert result.terminal and 'PANEL_RUNTIME_OK' in result.text
            assert detail.get('model')==config['model'] and ack.get('modelId')==config['model']
            print(json.dumps(dict(status='PASS',terminal=result.terminal,model=detail.get('model'),reasoning=detail.get('modelReasoningEffort'),profileAcknowledged=bool(ack),QQSends=0)),flush=True)
        finally:
            current=store.get_chat(chat['umo'])
            if current and current.get('admin_session_id'):
                ok,_=await runtime._invalidate_session(runtime.admin_client,current['admin_session_id'])
                print(json.dumps(dict(disposableSessionCleaned=ok)),flush=True)
            await runtime.stop()

asyncio.run(main())
