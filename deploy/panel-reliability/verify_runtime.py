"""Isolated real QQ executor acceptance. Run inside AstrBot after deployment.

Examples:
  python verify_runtime.py --scopes admin public --cases direct tools
  python verify_runtime.py --scopes admin --profiles /tmp/validation-profiles.json

The production QQ transport is never invoked. Only a temporary, non-QQ window
and short-lived read token enter the bridge DB; the actual HAPI runner, provider,
model, scoped MCP endpoint and profile acknowledgement are exercised. All test
sessions and records are reconciled and removed. No pending real task is replayed.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import importlib
import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import uuid


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


class AcceptanceFailure(RuntimeError):
    """Only static, locally generated diagnostics may be printed."""


def load_runtime(data, plugin_root=None):
    # Loading all of AstrBot would boot a second embedding/plugin stack inside
    # the production memory cgroup. The bridge runtime only needs its logger.
    api = types.ModuleType('astrbot.api')
    api.logger = logging.getLogger('qq-runtime-verification')
    sys.modules['astrbot'] = types.ModuleType('astrbot')
    sys.modules['astrbot.api'] = api
    for name in ('astrbot_plugin_hapi_connector', 'astrbot_plugin_codex_qq_bridge'):
        package = types.ModuleType(name)
        package.__path__ = [str(Path(plugin_root) if plugin_root and name == 'astrbot_plugin_codex_qq_bridge'
                                else data / 'plugins' / name)]
        sys.modules[name] = package
    runtime = importlib.import_module('astrbot_plugin_codex_qq_bridge.bridge_runtime')
    store = importlib.import_module('astrbot_plugin_codex_qq_bridge.store')
    inbox = importlib.import_module('astrbot_plugin_codex_qq_bridge.group_inbox')
    return runtime, store, inbox


def production_prompt_builder(path, config, store, instruction):
    """Use the exact production prompt methods without booting another AstrBot.

    Synthetic history is deliberately stored in the isolated DB. No user's
    private history, persona text or context credential is printed by acceptance.
    """
    tree = ast.parse(Path(path).read_text(encoding='utf-8-sig'))
    methods = [node for cls in tree.body if isinstance(cls, ast.ClassDef)
               for node in cls.body if isinstance(node, ast.FunctionDef)
               and node.name in ('_build_prompt', '_load_persona')]
    if len(methods) != 2:
        raise AcceptanceFailure('Production prompt builder shape changed')
    namespace = dict(json=json, Path=Path, sqlite3=sqlite3,
                     logger=logging.getLogger('qq-runtime-verification'), GROUP_INSTRUCTION=instruction)
    exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])),
                 str(path), 'exec'), namespace)
    holder = types.SimpleNamespace(config=config, store=store)
    from astrbot_plugin_codex_qq_bridge.conversation_state import ConversationState
    conversation_state=ConversationState(store.path)
    holder._conversation_state=lambda:conversation_state
    holder._load_persona = types.MethodType(namespace['_load_persona'], holder)
    return types.MethodType(namespace['_build_prompt'], holder)


def metrics(snapshot):
    def duration(start, end):
        a, b = snapshot.get(start), snapshot.get(end)
        return round((b-a)*1000) if a is not None and b is not None and b >= a else None
    return dict(preparationMs=duration('executionStartedAt','requestAcceptedAt'),
        firstVisibleOutputMs=duration('requestAcceptedAt','firstOutputObservedAt'),
        executionMs=duration('executionStartedAt','terminalObservedAt'),
        runtimeSubmissionCount=snapshot.get('runtimeSubmissionCount'),
        observedToolCallCount=snapshot.get('toolCallCount'),
        modelCallCount=None, firstTokenMs=None)


async def verify(args):
    data = Path(args.data)
    base = data / 'plugin_data/astrbot_plugin_codex_qq_bridge'
    runtime_module, store_module, inbox_module = load_runtime(data, args.plugin_root)
    config = json.loads((data / 'config/astrbot_plugin_codex_qq_bridge_config.json').read_text())
    prefix = 'panel-validation:' + uuid.uuid4().hex
    workspace = '/root/data/tmp/' + prefix.replace(':', '-')
    # Isolate storage only. Never override machine preference: doing so previously
    # tested qq-public while real group traffic selected an unconfigured qq-pc.
    config.update(admin_workspace=workspace, task_execution_timeout=min(1800,args.timeout))
    production = store_module.BridgeStore(str(base / 'bridge.db'))
    document = json.loads(Path(args.profiles or base / 'admin-panel/runtime-profiles.json').read_text())
    failures = []
    permission_denials = []

    async def permission(mode, sid, rid, request):
        # A disposable UMO has no active QQ event to send with. Additionally deny
        # shell, write and send permissions; only scoped recent retrieval passes.
        encoded = json.dumps(request, ensure_ascii=False)
        readonly = ('qq_context' in encoded and re.search(r'\brecent\b', encoded)
                    and not re.search(r'qq_group_reply|send_message|send_private_msg|send_group_msg|exec_command|shell_command', encoded))
        if not readonly:
            permission_denials.append(str(rid))
        return ('approve', None) if readonly else ('deny', None)

    with tempfile.TemporaryDirectory(prefix='qq-panel-validation-') as folder:
        directory = Path(folder)
        (directory / 'admin-panel').mkdir()
        (directory / 'admin-panel/runtime-profiles.json').write_text(json.dumps(document))
        for optional in ('native-connection.json',):
            source = base / 'admin-panel' / optional
            if source.exists():
                shutil.copyfile(source, directory / 'admin-panel' / optional)
        store = store_module.BridgeStore(str(directory / 'bridge.db'))
        build_prompt = production_prompt_builder(
            (Path(args.plugin_root) if args.plugin_root else data / 'plugins/astrbot_plugin_codex_qq_bridge') / 'main.py',
            config, store, inbox_module.GROUP_INSTRUCTION)
        observations = {}
        def observe(chat, snapshot):
            observations[chat['umo']] = dict(snapshot)
        runtime = runtime_module.CodexBridgeRuntime(config, store, permission, observation_callback=observe)
        await runtime.start()
        try:
            for scope in args.scopes:
                mode = 'server' if scope == 'admin' else 'normal'
                profile = document.get('profiles', {}).get(scope)
                if not profile:
                    raise RuntimeError('Missing selected scope profile')
                for case in args.cases:
                    umo = prefix + ':' + scope + ':' + case
                    marker = 'MCP_VERIFIED_' + uuid.uuid4().hex[:12]
                    production.ensure_chat(umo, 'private', '0')
                    row = production.add_message(umo=umo,message_id='1',sender_id='0',sender_name='isolated-verification',
                        sent_at=int(time.time()),text=marker,attachments=[])
                    token = production.issue_context_token(umo,ttl_seconds=min(args.timeout+30,1800),max_message_row_id=row)
                    chat = store.ensure_chat(umo, 'group' if scope == 'public' and case == 'identity' else 'private', '0')
                    chat['_context_token'] = token
                    config['admin_workspace'] = workspace + '-' + case
                    expected_workspace = None
                    started = time.monotonic()
                    prior_denials = len(permission_denials)
                    try:
                        report(stage='starting',scope=scope,case=case,model=profile['modelId'],harness=profile['harnessId'])
                        if profile['harnessId'] == 'codex':
                            expected_workspace = await runtime._workspace(chat,mode)
                        if case == 'direct':
                            prompt = (inbox_module.GROUP_INSTRUCTION + '\n【本轮收件箱】\n' + json.dumps({
                                'revision':1,'messages':[{'message_id':'1','sender_id':'0','sender_name':'verification',
                                'text':'计算 17×23，只需结果','task_id':'isolated','status':'running','has_attachments':False}],
                                'reply_now':False},ensure_ascii=False))
                        elif case == 'identity':
                            request_text = '你是什么模型？'
                            chat['_group_inbox'] = inbox_module.GroupInbox(umo=umo)
                            chat['_group_inbox'].items['1'] = {'text':request_text}
                            store.add_message(umo=umo,message_id='1',sender_id='0',sender_name='verification',
                                sent_at=int(time.time()),text=request_text,attachments=[])
                            envelope = json.dumps({'revision':1,'messages':[{
                                'message_id':'1','sender_id':'0','sender_name':'verification',
                                'text':request_text,'task_id':'isolated','status':'running','has_attachments':False}],
                                'reply_now':False},ensure_ascii=False)
                            prompt = build_prompt(chat, '0', envelope, token, mode)
                            report(stage='full_prompt_built',scope=scope,case=case,promptChars=len(prompt))
                        else:
                            prompt = ('Use the qq_context MCP request tool exactly once with action="recent", limit=1, token="'+token+'". '
                                'Read the returned message text. Reply exactly [[QQ_REPLY]]<that text>[[/QQ_REPLY]]. '
                                'Do not call any sending or writing tool. Do not disclose the token.')
                        result = await asyncio.wait_for(runtime.run(chat=chat,mode=mode,prompt=prompt,upload_sources=[]),args.timeout)
                        if not result.terminal:
                            raise AcceptanceFailure('Missing terminal confirmation')
                        if case == 'direct':
                            if not re.fullmatch(r'(?:\[\[QQ_MESSAGE:1\]\])?\s*(?:17\s*[×x*]\s*23\s*[=＝]\s*)?391[。.!！]?\s*(?:\[\[/QQ_MESSAGE\]\])?',result.text):
                                raise AcceptanceFailure('Unexpected direct result (content withheld)')
                        elif case == 'identity':
                            if profile['modelId'].casefold() not in result.text.casefold():
                                raise AcceptanceFailure('Identity answer does not match acknowledged runtime model')
                            if token in result.text or 'qqroute_' in result.text:
                                raise AcceptanceFailure('Identity answer exposed internal routing data')
                        elif result.text != marker:
                            raise AcceptanceFailure('Read-only MCP result does not match temporary message')
                        ack = json.loads((directory / f'admin-panel/applied-{scope}.json').read_text())
                        for key, expected in {'profileVersion':profile['version'],'modelId':profile['modelId'],
                            'providerId':profile['providerId'],'runtimeModelId':profile.get('runtimeModelId')}.items():
                            if ack.get(key) != expected:
                                raise AcceptanceFailure('Profile acknowledgement mismatch: '+key)
                        snapshot = observations.get(umo,{})
                        observed_calls = snapshot.get('toolCallCount')
                        execution_machine = {}
                        if profile['harnessId'] == 'codex':
                            client = runtime.client_for_mode(mode)
                            detail = await runtime_module.session_ops.fetch_session_detail(client,result.session_id)
                            if detail.get('model') != (profile.get('runtimeModelId') or profile['modelId']):
                                raise AcceptanceFailure('Effective executor model mismatch')
                            metadata = detail.get('metadata') or {}
                            execution_machine = {key: metadata.get(key) for key in ('host', 'machineId')}
                            if profile.get('runtimeModelId'):
                                allowed = document.get('providerRelayMachines', {}).get(scope, [])
                                if metadata.get('host') not in allowed or not metadata.get('machineId'):
                                    raise AcceptanceFailure('Executor machine is not configured for the selected provider relay')
                            messages = await runtime_module.session_ops.fetch_messages(client,result.session_id,limit=100)
                            raw = json.dumps(messages)
                            if case == 'tools' and ('tool-call-result' not in raw or 'qq_context' not in raw):
                                raise AcceptanceFailure('No actual MCP tool result in executor history')
                            tool_names = []
                            for message in messages:
                                inner = (message.get('content') or {}).get('content') or {}
                                event = inner.get('data') or {} if isinstance(inner, dict) else {}
                                if event.get('type') == 'tool-call':
                                    tool_names.append(str(event.get('name') or event.get('toolName') or 'unknown'))
                            # HAPI represents its reasoning display as a synthetic
                            # tool. It performs no external operation; never read
                            # or print its arguments/private reasoning content.
                            actual_tools = [name for name in tool_names if name != 'CodexReasoning']
                            if case in ('direct', 'identity') and actual_tools:
                                report(stage='unexpected_tools',scope=scope,case=case,
                                       toolNames=[name[:100] for name in actual_tools])
                                raise AcceptanceFailure('Direct reply still made unnecessary tool calls')
                        if len(permission_denials) != prior_denials:
                            raise AcceptanceFailure('Model attempted a non-permitted operation during read-only acceptance')
                        report(status='PASS',scope=scope,case=case,model=profile['modelId'],provider=profile['providerId'],
                            harness=profile['harnessId'],executionMachine=execution_machine,QQSends=0,elapsedMs=round((time.monotonic()-started)*1000),**metrics(snapshot))
                    except Exception as exc:
                        failures.append(scope+':'+case)
                        # Never dump upstream content, exception response bodies, or
                        # request prompts containing a short-lived context token.
                        report(status='FAIL',scope=scope,case=case,errorType=type(exc).__name__,
                            reason=str(exc) if isinstance(exc, AcceptanceFailure) else 'Executor failed (upstream content withheld).',
                            permissionDeniedCount=len(permission_denials)-prior_denials,
                            elapsedMs=round((time.monotonic()-started)*1000),**metrics(observations.get(umo,{})))
                    finally:
                        production.revoke_context_token(token)
                        current = store.get_chat(umo)
                        sid = current.get('admin_session_id' if mode == 'server' else 'public_session_id')
                        try:
                            if profile['harnessId'] == 'codex':
                                client = runtime.client_for_mode(mode)
                                data = await client.get_json('/api/sessions')
                                # Reconcile a spawn whose response was lost or
                                # whose binding was detached by failure cleanup.
                                candidates = {s['id'] for s in data.get('sessions',[]) if expected_workspace and
                                              (s.get('metadata') or {}).get('path') == expected_workspace}
                                if sid and not sid.startswith('native:'):
                                    candidates.add(sid)
                                for candidate in candidates:
                                    detail = await runtime_module.session_ops.fetch_session_detail(client,candidate)
                                    if detail.get('active') is not False:
                                        ok, _ = await runtime._invalidate_session(client,candidate)
                                        if not ok:
                                            raise RuntimeError('Validation session cleanup failed; manual reconciliation required')
                                    deleted, _ = await runtime_module.session_ops.delete_session(client,candidate)
                                    if not deleted:
                                        raise RuntimeError('Validation session deletion failed; archived history retained')
                        finally:
                            with production._connect() as db:
                                db.execute('DELETE FROM messages WHERE umo=?',(umo,))
                                db.execute('DELETE FROM chats WHERE umo=?',(umo,))
        finally:
            await runtime.stop()
    report(stage='complete',failed=failures,QQSends=0)
    return bool(failures)


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument('--data',default='/AstrBot/data')
    value.add_argument('--profiles',help='Optional isolated runtime-profiles.json; never overwrites production selections')
    value.add_argument('--plugin-root',help='Optional isolated candidate bridge source; connector still uses the installed source')
    value.add_argument('--scopes',nargs='+',choices=['admin','public'],default=['admin','public'])
    value.add_argument('--cases',nargs='+',choices=['direct','tools','identity'],default=['direct','tools'])
    value.add_argument('--timeout',type=int,default=240)
    return value


if __name__ == '__main__':
    raise SystemExit(asyncio.run(verify(parser().parse_args())))
