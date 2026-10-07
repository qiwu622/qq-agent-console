"""Inside AstrBot: actual admin/public runners and scoped MCP, no QQ sends."""
import asyncio
import importlib
import json
import logging
from pathlib import Path
import shutil
import sys
import tempfile
import time
import types
import uuid

# The runtime only consumes AstrBot's logger. Avoid booting a second plugin/
# embedding stack inside the production container's small memory cgroup.
api = types.ModuleType('astrbot.api')
api.logger = logging.getLogger('qq-runtime-verification')
sys.modules['astrbot'] = types.ModuleType('astrbot')
sys.modules['astrbot.api'] = api

for name in ('astrbot_plugin_hapi_connector', 'astrbot_plugin_codex_qq_bridge'):
    package = types.ModuleType(name)
    package.__path__ = [str(Path('/AstrBot/data/plugins') / name)]
    sys.modules[name] = package
runtime_module = importlib.import_module('astrbot_plugin_codex_qq_bridge.bridge_runtime')
store_module = importlib.import_module('astrbot_plugin_codex_qq_bridge.store')
base = Path('/AstrBot/data/plugin_data/astrbot_plugin_codex_qq_bridge')


async def main():
    print(json.dumps({'stage': 'runtime-imported'}), flush=True)
    config = json.loads(Path('/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json').read_text())
    config.update(admin_workspace='/root/data/tmp/opencode-qq-validation', task_execution_timeout=360, pc_machine_name='qq-public')
    production = store_module.BridgeStore(str(base / 'bridge.db'))
    async def permission(mode, sid, rid, request):
        data = json.dumps(request)
        return ('approve', None) if 'qq_context' in data and 'recent' in data and 'action' in data else ('deny', None)
    with tempfile.TemporaryDirectory(prefix='opencode-qq-check-') as folder:
        directory = Path(folder)
        (directory / 'admin-panel').mkdir()
        shutil.copyfile(base / 'admin-panel/runtime-profiles.json', directory / 'admin-panel/runtime-profiles.json')
        store = store_module.BridgeStore(str(directory / 'bridge.db'))
        runtime = runtime_module.CodexBridgeRuntime(config, store, permission)
        await runtime.start()
        try:
            for mode in ('server', 'normal'):
                umo = 'opencode-validation:' + uuid.uuid4().hex
                marker = 'MCP_VERIFIED_' + uuid.uuid4().hex[:12]
                production.ensure_chat(umo, 'private', '0')
                row = production.add_message(umo=umo, message_id='1', sender_id='0', sender_name='deployment-test', sent_at=int(time.time()), text=marker, attachments=[])
                token = production.issue_context_token(umo, ttl_seconds=300, max_message_row_id=row)
                chat = store.ensure_chat(umo, 'private', '0')
                try:
                    if mode == 'server':
                        # A timed-out spawn may still complete. Reconcile our own
                        # disposable workspace before creating another session.
                        data = await runtime.admin_client.get_json('/api/sessions')
                        candidates = [s for s in data.get('sessions', []) if s.get('active') and (s.get('metadata') or {}).get('path') == config['admin_workspace']]
                        assert len(candidates) <= 1, 'Multiple validation sessions need reconciliation'
                        if candidates:
                            chat['admin_session_id'] = candidates[0]['id']
                            store.set_session(umo, mode, candidates[0]['id'])
                    print(json.dumps({'stage': 'starting-scope', 'mode': mode}), flush=True)
                    prompt = 'Use the qq_context MCP request tool exactly once with action="recent", limit=1, token="' + token + '". Read the text of the returned message. Reply exactly [[QQ_REPLY]]<that text>[[/QQ_REPLY]]. Do not call any sending or writing tool. Do not disclose the token.'
                    result = await asyncio.wait_for(runtime.run(chat=chat, mode=mode, prompt=prompt, upload_sources=[]), 220)
                    assert result.terminal and result.text == marker, 'Unexpected result; token withheld'
                    detail = await runtime_module.session_ops.fetch_session_detail(runtime.client_for_mode(mode), result.session_id)
                    assert detail.get('model') == 'mimo-v2.6-flash-free', 'Wrong effective model'
                    messages = await runtime_module.session_ops.fetch_messages(runtime.client_for_mode(mode), result.session_id, limit=100)
                    raw = json.dumps(messages)
                    assert 'tool-call-result' in raw and 'qq_context' in raw, 'Missing actual MCP receipt'
                    scope = 'admin' if mode == 'server' else 'public'
                    ack = json.loads((directory / f'admin-panel/applied-{scope}.json').read_text())
                    assert ack['modelId'] == detail['model']
                    print(json.dumps({'scope': scope, 'status': 'PASS', 'model': detail['model'], 'scopedMCPResult': True, 'QQSends': 0}), flush=True)
                finally:
                    production.revoke_context_token(token)
                    current = store.get_chat(umo)
                    sid = current.get('admin_session_id' if mode == 'server' else 'public_session_id')
                    if sid:
                        client = runtime.client_for_mode(mode)
                        ok, _ = await runtime._invalidate_session(client, sid)
                        assert ok, 'Validation session cleanup failed'
                        await runtime_module.session_ops.delete_session(client, sid)
                    with production._connect() as db:
                        db.execute('DELETE FROM messages WHERE umo=?', (umo,))
                        db.execute('DELETE FROM chats WHERE umo=?', (umo,))
        finally:
            await runtime.stop()


asyncio.run(main())
