from __future__ import annotations

import asyncio
import base64
import inspect
import hashlib
import json
import mimetypes
import os
import posixpath
import re
import time
import uuid
from dataclasses import dataclass, field
from contextvars import ContextVar
from pathlib import PurePosixPath

import aiohttp
import logging
logger = logging.getLogger("qq-agent")

from .hapi_dependencies import AsyncHapiClient, file_ops, formatters, session_ops

from .store import BridgeStore
from .stream_io import read_stream_limited
from .turn_queue import QueueRejected
from .reply_contract import unrelated_clock_reply
from .runtime_profiles import read_profile, acknowledge_profile
from .deployment_guard import DeploymentDeferred, active_deployment_lease


QQ_REPLY_RE = re.compile(r"\[\[QQ_REPLY\]\](.*?)\[\[/QQ_REPLY\]\]", re.S)
IMAGE_RE = re.compile(r"\[\[HAPI_IMAGE:([^\]\r\n]+)\]\]")
FILE_RE = re.compile(r"\[\[HAPI_FILE:([^\]\r\n]+)\]\]")


class CodexTurnError(RuntimeError):
    """A terminal failure reported by HAPI, rather than a silent timeout."""

    def __init__(self, message: str, *, incompatible_history: bool = False, retryable: bool = False,
                 history_rejected: bool = False):
        super().__init__(message)
        self.incompatible_history = incompatible_history
        self.retryable = retryable
        self.history_rejected = history_rejected


class SessionTransitionBlocked(RuntimeError):
    """A previous run must remain intact while a new profile waits."""


@dataclass
class BridgeResult:
    text: str = ""
    images: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    session_id: str = ""
    workspace: str = ""
    mode: str = "normal"
    outcome: str = "final"
    terminal: bool = False
    turn_id: str = ""
    attachment_receipts: list[dict] = field(default_factory=list)


class CodexBridgeRuntime:
    DeploymentDeferred = DeploymentDeferred

    @staticmethod
    def deployment_paused(db_path):
        return active_deployment_lease(db_path) is not None

    def __init__(
        self,
        config,
        store: BridgeStore,
        permission_callback,
        progress_callback=None,
        run_context_callback=None,
        observation_callback=None,
    ):
        self.config = config
        self._panel_profile = ContextVar('qq_panel_profile', default={})
        self.store = store
        self.permission_callback = permission_callback
        self.progress_callback = progress_callback
        self.run_context_callback = run_context_callback
        self.observation_callback = observation_callback
        self._observation = ContextVar('qq_runtime_observation', default=None)
        self.admin_client = AsyncHapiClient(
            endpoint=str(config.get("hapi_endpoint", "")).rstrip("/"),
            access_token=str(config.get("access_token", "")),
            proxy_url=str(config.get("proxy_url", "") or "") or None,
        )
        self.public_client = AsyncHapiClient(
            endpoint=str(config.get("public_hapi_endpoint", "http://172.21.0.1:3007")).rstrip("/"),
            access_token=str(config.get("public_access_token", "")),
            proxy_url=None,
        )
        self.client = self.admin_client
        self._http: aiohttp.ClientSession | None = None
        # Independent lanes prevent public work from starving administrator requests.
        self._request_gates = {'normal': asyncio.Semaphore(max(1,min(int(config.get('public_concurrency',2)),2))),
                               'admin': asyncio.Semaphore(1)}
        self.max_file_bytes = max(1, min(int(config.get("max_file_mb", 100)), 100)) * 1024 * 1024

    async def start(self):
        await asyncio.gather(self.admin_client.init(), self.public_client.init())
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=35))

    async def stop(self):
        if self._http and not self._http.closed:
            await self._http.close()
        self._http = None
        await asyncio.gather(self.admin_client.close(), self.public_client.close())

    def client_for_mode(self, mode: str):
        return self.admin_client if mode in ("server", "pc_admin") else self.public_client

    def _runtime_setting(self, key, default):
        variable = getattr(self, '_panel_profile', None)
        profile = variable.get() if variable else {}
        if key == 'model' and profile.get('runtimeModelId'):
            return profile['runtimeModelId']
        name = {'model':'modelId','reasoning_effort':'reasoningEffort'}.get(key)
        return profile.get(name, self.config.get(key, default))

    async def _observe(self, **fields):
        variable = getattr(self, '_observation', None)
        observation = variable.get() if variable else None
        if observation is None:
            return
        observation.update(fields)
        callback = getattr(self, 'observation_callback', None)
        if callback:
            # Telemetry is best-effort and cannot retry an operation or turn a
            # successfully delivered result into a failed user task.
            try:
                result = callback(observation['_chat'], {k:v for k,v in observation.items() if not k.startswith('_')})
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.warning('Runtime observation could not be persisted')

    def _observed_profile(self, session_detail=None):
        variable = getattr(self, '_panel_profile', None)
        profile = variable.get() if variable else {}
        metadata = (session_detail or {}).get('metadata') or {}
        return {'modelId':profile.get('modelId', self.config.get('model', 'gpt-5.6-sol')),
                'providerId':profile.get('providerId', ''), 'harnessId':profile.get('harnessId', 'codex'),
                'profileVersion':profile.get('version'), 'runtimeModelId':profile.get('runtimeModelId'),
                'machineId':metadata.get('machineId'), 'machineHost':metadata.get('host')}

    async def _observe_messages(self, sid, messages):
        variable = getattr(self, '_observation', None)
        observation = variable.get() if variable else None
        if observation is None or not messages:
            return
        seen = observation.setdefault('_tool_ids', set())
        for message in messages:
            content = message.get('content') or {}
            if content.get('role') not in ('agent', 'assistant'):
                continue
            inner = content.get('content') or {}
            data = inner.get('data') or {} if isinstance(inner, dict) else {}
            if data.get('type') == 'tool-call' and data.get('name') != 'CodexReasoning':
                reference = data.get('callId') or data.get('call_id') or data.get('id') or str(message.get('seq'))
                seen.add((sid, str(reference)))
            if self._codex_message(content) and not observation.get('firstOutputObservedAt'):
                observation['firstOutputObservedAt'] = time.time()
        await self._observe(toolCallCount=len(seen), phase='executing')

    async def run(
        self, **kwargs,
    ) -> BridgeResult:
        chat, mode = kwargs['chat'], kwargs['mode']
        gates = getattr(self, '_request_gates', None)
        gate = gates['normal' if mode == 'normal' else 'admin'] if gates else self._request_gate
        await gate.acquire()
        if active_deployment_lease(getattr(getattr(self, 'store', None), 'path', None)):
            gate.release()
            raise DeploymentDeferred('deployment lease active; executor input was not submitted')
        profile_token = None
        observation_token = None
        profile = {}
        try:
            if not hasattr(self, '_observation'):
                self._observation = ContextVar('qq_runtime_observation', default=None)
            observation_token = self._observation.set({'runId':uuid.uuid4().hex, '_chat':chat,
                'runtimeSubmissionCount':0, 'toolCallCount':0, 'executionStartedAt':time.time()})
            if getattr(self, '_panel_profile', None) is not None and getattr(self.store, 'path', None):
                profile_token = self._panel_profile.set(read_profile(self.store.path, mode))
            timeout = max(300, min(int(self.config.get('task_execution_timeout', 1800)), 1800))
            budget=asyncio.timeout(timeout)
            async with budget:
                profile = self._panel_profile.get() if getattr(self, '_panel_profile', None) else {}
                await self._observe(phase='preparing')
                if profile.get('harnessId') in ('claude-code', 'deepseek-harness'):
                    from .native_runtime import run_native
                    await self._observe(runtimeSubmissionCount=None, toolCallCount=None)
                    result = await run_native(self, **kwargs)
                else:
                    result = await self._run(**kwargs)
                await self._observe(phase='awaiting_delivery', terminalObservedAt=time.time())
                return result
        except TimeoutError as exc:
            await self._observe(phase='blocked')
            reason=f'任务达到 {timeout} 秒执行上限' if budget.expired() else '执行器接口连接超时'
            raise TimeoutError(str(exc) or reason+'，进度已保留，需核对后继续') from exc
        except (Exception, asyncio.CancelledError) as exc:
            await self._observe(phase='blocked')
            if mode == 'normal' and profile.get('harnessId', 'codex') == 'codex' and not isinstance(exc, SessionTransitionBlocked):
                # A failed/cancelled turn must never become the next user's session.
                sid = chat.get('public_session_id')
                self.store.set_session(chat['umo'], mode, None)
                chat['public_session_id'] = None
                if sid:
                    try:
                        ok, detail = await asyncio.wait_for(self._invalidate_session(self.public_client, sid), 15)
                        if not ok:
                            logger.warning('Failed public session cleanup for %s', sid[:8])
                    except (Exception, asyncio.CancelledError):
                        logger.warning('Public session cleanup timed out for %s', sid[:8])
            raise
        finally:
            await self._observe(endedAt=time.time())
            if observation_token is not None:
                self._observation.reset(observation_token)
            if profile_token is not None:
                self._panel_profile.reset(profile_token)
            restore=getattr(self,'_correction_modes',{}).pop(chat.get('umo',''),None)
            if restore:
                client,sid,previous_mode=restore
                try:await asyncio.wait_for(session_ops.set_permission_mode(client,sid,previous_mode),15)
                except Exception:self.store.audit('correction_restore_deferred','session remains read-only',umo=chat['umo'])
            gate.release()

    async def _run(
        self,
        *,
        chat: dict,
        mode: str,
        prompt: str,
        upload_sources: list[dict],
        project: dict | None = None,
        task: dict | None = None,
    ) -> BridgeResult:
        client = self.client_for_mode(mode)
        workspace = await self._workspace(chat, mode, project)
        await self._report_progress(mode, task, "正在连接 Codex 节点")
        history_resets = 0
        transient_retries = 0
        corrected = False
        finalized_parts = []
        while True:
            sid = await self._ensure_session(client, chat, mode, workspace, project, task)
            variable = getattr(self, '_panel_profile', None)
            identity_context = ""
            confirmed = None
            if variable and variable.get():
                confirmed = await self._confirm_session_profile(client, sid, mode)
                acknowledge_profile(self.store.path, mode, variable.get(), sid, session_detail=confirmed)
                await self._observe(executionProfile=self._observed_profile(confirmed))
                identity_context = self._confirmed_identity_context(variable.get(), confirmed, mode)
            self.store.audit('runtime_stage','session_ready',umo=chat['umo'])
            if '@@QQ_CONTEXT_ENDPOINT@@' in prompt:
                detail = confirmed if confirmed is not None else await session_ops.fetch_session_detail(client,sid)
                host = str((detail.get('metadata') or {}).get('host') or '')
                pc_names = {str(self.config.get('pc_machine_name','qq-pc')),str(self.config.get('pc_admin_machine_name','pc-admin'))}
                endpoint = self.config.get('context_pc_endpoint','http://127.0.0.1:36190') if host in pc_names or mode=='pc_admin' else self.config.get('context_server_endpoint','unix:///run/qq-context/context.sock')
                prompt = prompt.replace('@@QQ_CONTEXT_ENDPOINT@@',str(endpoint))
            await self._publish_run_context(chat["umo"], client, sid, workspace, mode)
            before = await session_ops.fetch_messages(client, sid, limit=10)
            self.store.audit('runtime_stage','history_read',umo=chat['umo'])
            baseline = max((int(item.get("seq", 0)) for item in before), default=0)
            if not corrected:
                attachments = await self._upload_sources(client, sid, upload_sources)
            self.store.audit('runtime_stage',f'attachments_uploaded count={len(attachments)}',umo=chat['umo'])
            chat['_attachment_receipts'] = attachments
            await self._report_progress(mode, task, "任务已提交，Codex 正在处理")
            wire_attachments=[{k:v for k,v in a.items() if k in ('id','filename','mimeType','size','path')} for a in attachments]
            request_id='qq-'+uuid.uuid4().hex
            self.store.audit('runtime_stage','message_send_started request='+request_id,umo=chat['umo'])
            observation = self._observation.get() if getattr(self, '_observation', None) else None
            await self._observe(runtimeSubmissionCount=(observation or {}).get('runtimeSubmissionCount',0)+1,
                                sessionId=sid, nextRetryAt=None)
            # Keep the user's base prompt intact: a retry/correction gets exactly
            # one identity snapshot, from this turn's confirmed execution profile.
            ok, description = await session_ops.send_message(client, sid, identity_context + prompt, wire_attachments, request_id=request_id)
            if not ok:
                raise RuntimeError(description)
            self.store.audit('runtime_stage','message_accepted request='+request_id,umo=chat['umo'])
            if '_memory_generation' in chat:
                from .conversation_memory import ConversationMemory
                def record_memory_turn():
                    ConversationMemory(self.store.path).record_turn(chat['umo'],mode,sid,chat['_memory_generation'])
                try:
                    await asyncio.to_thread(record_memory_turn)
                except Exception:
                    # The executor already accepted the request. An optional
                    # context counter must not orphan or resubmit that turn.
                    logger.warning('Conversation memory turn counter was not persisted')
                chat['_memory_rebase']=False
            if observation is not None and not observation.get('requestAcceptedAt'):
                await self._observe(requestAcceptedAt=time.time(), phase='waiting_model')
            else:
                await self._observe(phase='waiting_model')
            await self._publish_run_context(chat['umo'], client, sid, workspace, mode, input_ready=True,
                                            attachment_receipts=attachments, baseline=baseline, request_id=request_id,
                                            correction_readonly=corrected)
            try:
                final_text = await self._wait_for_final(client, sid, baseline, mode, task, correction_readonly=corrected)
                inbox=chat.get('_group_inbox')
                goals=[x['text'] for x in inbox.items.values()] if inbox else [chat.get('_user_goal',prompt)]
                off_topic=unrelated_clock_reply(final_text,goals)
                unanswered=self._unanswered_final(inbox,final_text)
                empty=not final_text.strip() and not inbox
                if off_topic or empty or (unanswered and not corrected):
                    if corrected:raise CodexTurnError('模型连续偏离任务或未给出结果；已保留原目标和执行记录')
                    detail=await session_ops.fetch_session_detail(client,sid)
                    previous_mode=detail.get('permissionMode') or 'default'
                    ok,_=await session_ops.set_permission_mode(client,sid,'read-only')
                    if not ok:raise CodexTurnError('已拦截偏题报时，但无法建立只读纠正环境；任务保持受阻')
                    if not hasattr(self,'_correction_modes'):self._correction_modes={}
                    self._correction_modes[chat['umo']]=(client,sid,previous_mode)
                    corrected=True
                    if not off_topic and '[[QQ_MESSAGE:' in final_text:
                        finalized_parts.append(final_text)
                    prompt=('上一轮未给出完整答复。现在仅做一次结果整理，不能重新执行原任务。只读取既有消息、附件和执行记录；'
                            '禁止再次执行任何外部写入操作、命令或任务提交。给出原任务的结果，或明确受阻原因。'
                            '继续遵循引用回复与收件箱协议；已送达的回复不要重发。待答消息：'+json.dumps(unanswered,ensure_ascii=False)+
                            '\n上一轮文本：'+final_text+'\n原请求：\n'+prompt)
                    self.store.audit('off_topic_correction' if off_topic else 'final_reply_recovery','one read-only result finalization',umo=chat['umo'])
                    continue
                if not final_text.strip() and inbox:
                    final_text='GROUP_DONE'
                break
            except CodexTurnError as exc:
                if exc.retryable and transient_retries < 2:
                    delay = 30 * (2 ** transient_retries)
                    transient_retries += 1
                    await self._observe(phase='retrying', retryAttempt=transient_retries,
                                        nextRetryAt=time.time()+delay)
                    self.store.audit("upstream_retry", f"mode={mode} sid={sid} delay={delay}", umo=chat["umo"])
                    await self._report_progress(mode, task, f"模型接口暂时繁忙，{delay} 秒后自动重试")
                    await asyncio.sleep(delay)
                    continue
                # Retire rejected history even when this task already performed
                # work. Detaching a bad session is separate from replaying a task.
                if not (exc.history_rejected or exc.incompatible_history):
                    raise
                reset_ok, _ = await self._invalidate_session(client, sid)
                if mode == "pc_admin" and task:
                    self.store.update_admin_task(task["id"], session_id=None)
                    task["session_id"] = None
                else:
                    self.store.set_session(chat["umo"], mode, None)
                    chat["admin_session_id" if mode == "server" else "public_session_id"] = None
                replay = reset_ok and exc.incompatible_history and history_resets == 0
                self.store.audit("session_history_reset", f"mode={mode} sid={sid} replay={replay}", umo=chat["umo"])
                if not replay:
                    raise
                history_resets += 1
        parsed = self.parse_output(final_text, workspace)
        if finalized_parts:
            parsed.text='\n'.join([self.parse_output(part,workspace).text for part in finalized_parts]+[parsed.text])
        parsed.session_id = sid
        parsed.workspace = workspace
        parsed.mode = mode
        parsed.terminal = True  # _wait_for_final requires a matching terminal boundary.
        observation = self._observation.get() if getattr(self,'_observation',None) else None
        parsed.turn_id = str(chat.get('_turn_id') or f'{sid}:{request_id}:{(observation or {}).get("terminalSeq",0)}')
        parsed.attachment_receipts = attachments
        return parsed

    @staticmethod
    def _unanswered_final(inbox, text):
        if not inbox:return []
        pending=[x for x in inbox.items.values() if x.get('seen') and not x.get('done')
                 and not x.get('proposed_final') and x.get('status') in ('queued','running')]
        covered=set(re.findall(r'\[\[QQ_MESSAGE:([^\]]+)\]\]',text))
        origins={}
        for item in sorted(inbox.items.values(),key=lambda x:x.get('row_id',0)):
            if not item.get('done') and item.get('reply_scope')!='message':
                origins.setdefault(item['task_id'],item['message_id'])
        covered_tasks={task_id for task_id,mid in origins.items() if mid in covered}
        if text.strip() and text.strip() not in ('GROUP_DONE','[[QQ_REPLY]]GROUP_DONE[[/QQ_REPLY]]') and '[[QQ_MESSAGE:' not in text and len({x['task_id'] for x in pending})==1:
            # A plain work result cannot silently answer a late chat/check-in.
            return [{'message_id':x['message_id'],'text':x.get('text','')} for x in pending
                    if x.get('reply_scope')=='message' and len(pending)>1]
        return [{'message_id':x['message_id'],'text':x.get('text','')} for x in pending
                if x['message_id'] not in covered and (x.get('reply_scope')=='message' or x['task_id'] not in covered_tasks)]

    @staticmethod
    def _confirmed_identity_context(profile, session_detail, mode):
        """Called only after profile confirmation; never serialize routing secrets."""
        identity = {key: profile[key] for key in ('modelId', 'providerId', 'harnessId')
                    if profile.get(key)}
        if str(identity.get('modelId', '')).startswith('qqroute_'):
            identity.pop('modelId')
        if session_detail.get('modelReasoningEffort'):
            identity['reasoningEffort'] = session_detail['modelReasoningEffort']
        if profile.get('version') is not None:
            identity['profileVersion'] = profile['version']
        identity['scope'] = 'public' if mode == 'normal' else 'admin'
        return ('【本轮已确认的执行配置】\n' + json.dumps(identity, ensure_ascii=False) + '\n'
                '以上是本轮执行器已确认的配置，优先于历史对话中的旧配置。modelId 是配置的模型名；'
                'providerId 是提供方配置标识，不据此推测账号、套餐或底层产品身份。后端路由别名不是模型名。'
                '仅询问当前模型、提供方、Harness 或思考强度时，直接依据以上已知值简短回答，'
                '不必读取文档或技能，也不必调用工具再次验证；未给出的属性应说明未知，不猜测。'
                '涉及 OpenAI/Codex 用法、配置步骤、版本功能等问题时，仍按需查阅官方文档。\n\n')

    async def _publish_run_context(
        self,
        umo: str,
        client,
        sid: str,
        workspace: str,
        mode: str,
        input_ready: bool = False,
        **extra,
    ) -> None:
        if self.run_context_callback is None:
            return
        from .execution_delivery import insertion_mode
        extra.setdefault('insertion_mode',insertion_mode({'client':client,'session_id':sid,**extra}))
        result = self.run_context_callback(
            umo,
            {
                "client": client,
                "session_id": sid,
                "workspace": workspace,
                "mode": mode,
                "input_ready": input_ready,
                **extra,
            },
        )
        if inspect.isawaitable(result):
            await result

    async def _workspace(self, chat: dict, mode: str, project: dict | None = None) -> str:
        if mode == "pc_admin":
            path = str((project or {}).get("path") or "").strip()
            if not path.startswith("/"):
                raise RuntimeError("电脑管理员项目路径未配置")
            return path
        if mode == "server":
            return str(self.config.get("admin_workspace", "/root/codex-qq-workspace/admin-3498083910"))
        endpoint = str(self.config.get("workspace_broker_endpoint", "http://172.21.0.1:6191")).rstrip("/")
        token = str(self.config.get("workspace_broker_token", ""))
        if not endpoint or not token or not self._http:
            raise RuntimeError("公共工作区代理未配置")
        url = f"{endpoint}/v1/workspaces/{chat['workspace_id']}"
        async with self._http.post(url, headers={"Authorization": f"Bearer {token}"}) as response:
            data = await response.json(content_type=None)
            if response.status != 200 or not data.get("path"):
                raise RuntimeError(f"公共工作区创建失败: HTTP {response.status}")
            return str(data["path"])

    async def _ensure_session(
        self,
        client,
        chat: dict,
        mode: str,
        workspace: str,
        project: dict | None = None,
        task: dict | None = None,
    ) -> str:
        if mode == "pc_admin" and not task:
            raise RuntimeError("电脑管理员任务上下文缺失")
        key = "admin_session_id" if mode == "server" else "public_session_id"
        sid = (task or {}).get("session_id") if mode == "pc_admin" else chat.get(key)
        profile_variable = getattr(self, '_panel_profile', None)
        route_id = (profile_variable.get() if profile_variable and mode in ('normal', 'server') else {}).get('runtimeModelId')
        if sid and route_id:
            # Provider histories can contain opaque provider-specific reasoning.
            # A route change affects a new idle conversation, never a live turn.
            # Keep the old session intact for inspection instead of abort/replay.
            try:
                detail = await session_ops.fetch_session_detail(client, sid)
                machine_matches = await self._session_matches_relay_machine(client, detail, mode)
            except Exception as exc:
                raise SessionTransitionBlocked('无法确认旧模型会话状态，新配置尚未接管；旧任务和请求保留') from exc
            retire = getattr(self.store, 'retire_offline_session', None)
            if retire and retire(chat.get('umo', ''), mode, sid, detail):
                chat[key] = None
                sid = None
            elif detail.get('thinking') is not False or (detail.get('agentState') or {}).get('requests'):
                raise SessionTransitionBlocked('旧模型会话仍在执行、等待审批或状态未知，新配置等待该轮结束；未重放请求')
            if sid and (str(detail.get('model') or '') != route_id or not machine_matches):
                self.store.audit('profile_session_detached', f'mode={mode} sid={sid}', umo=chat['umo'])
                self.store.set_session(chat['umo'], mode, None)
                chat[key] = None
                sid = None
        if sid and chat.get('_memory_rebase') and mode in ('server','normal'):
            # Compact only an explicitly idle session, preserving its audit log.
            # Never terminate/steer a busy session to make room for a summary.
            if not route_id:
                try:
                    detail=await session_ops.fetch_session_detail(client,sid)
                except Exception as exc:
                    raise SessionTransitionBlocked('无法确认旧会话状态，记忆压缩等待核实；没有重发操作') from exc
            if detail.get('thinking') is not False or (detail.get('agentState') or {}).get('requests'):
                raise SessionTransitionBlocked('旧会话仍在工作或等待确认，暂未切换记忆上下文')
            self.store.audit('memory_session_rebased',f'mode={mode} sid={sid}',umo=chat['umo'])
            self.store.set_session(chat['umo'],mode,None)
            chat[key]=None
            sid=None
        if sid:
            try:
                # Routed sessions were already checked above; retain that
                # consistent identity/state snapshot until final confirmation.
                if not route_id:
                    detail = await session_ops.fetch_session_detail(client, sid)
                if detail.get("active", False):
                    if self._session_uses_defaults(detail):
                        return sid
                    await self._apply_session_defaults(client, sid)
                    return sid
                ok, _, resumed_sid = await session_ops.resume_session(client, sid)
                if ok and resumed_sid:
                    if route_id:
                        resumed = await session_ops.fetch_session_detail(client, resumed_sid)
                        if (resumed.get('thinking') is not False
                                or (resumed.get('agentState') or {}).get('requests')
                                or not await self._session_matches_relay_machine(client, resumed, mode)):
                            raise SessionTransitionBlocked('恢复会话的运行器或任务状态未确认，本次请求未发送；旧会话保留')
                    if mode == "pc_admin" and task:
                        self.store.update_admin_task(task["id"], session_id=resumed_sid)
                        task["session_id"] = resumed_sid
                    else:
                        self.store.set_session(chat["umo"], mode, resumed_sid)
                        chat[key] = resumed_sid
                    if not route_id or not self._session_uses_defaults(resumed):
                        await self._apply_session_defaults(client, resumed_sid)
                    return resumed_sid
            except SessionTransitionBlocked:
                raise
            except Exception as exc:
                if route_id:
                    raise SessionTransitionBlocked('无法确认模型会话的恢复状态，本次请求未发送；旧会话保留') from exc
                logger.info("Codex QQ session %s is unavailable; creating a replacement", str(sid)[:8])

        preferred_machine = str(
            (project or {}).get("machine") or (task or {}).get("machine_name") or ""
        )
        machine = await self._select_machine(client, mode, preferred_machine)
        ok, description, sid = await session_ops.spawn_session(
            client,
            machine["id"],
            workspace,
            "codex",
            session_type="simple",
            yolo=bool(mode == "pc_admin" and self.config.get("auto_approve_admin", True)),
            model_reasoning_effort=str(self._runtime_setting("reasoning_effort", "max")),
            model=str(self._runtime_setting("model", "gpt-5.6-sol")),
        )
        if not ok or not sid:
            raise RuntimeError(description)
        if mode == "pc_admin" and task:
            self.store.update_admin_task(task["id"], session_id=sid, status="running")
            task["session_id"] = sid
        else:
            self.store.set_session(chat["umo"], mode, sid)
            chat[key] = sid
        project_label = str((project or {}).get("id") or chat["peer_id"])
        label = f"qq-{mode}-{project_label}"
        try:
            await session_ops.rename_session(client, sid, label[:80])
        except Exception:
            pass
        self.store.audit("session_spawned", f"mode={mode} sid={sid} machine={machine['id']}", umo=chat["umo"])
        return sid

    async def _apply_session_defaults(self, client, sid: str) -> None:
        """Apply the configured QQ defaults before reusing an existing session."""
        model = str(self._runtime_setting("model", "gpt-5.6-sol"))
        effort = str(self._runtime_setting("reasoning_effort", "max"))
        model_ok, model_message = await session_ops.set_model_mode(client, sid, model)
        effort_ok, effort_message = await session_ops.set_codex_reasoning_effort(
            client, sid, effort
        )
        if not model_ok or not effort_ok:
            raise RuntimeError(
                "无法为历史 Codex 会话应用默认模型设置: "
                f"model={model_message}; effort={effort_message}"
            )

    async def _confirm_session_profile(self, client, sid, mode=None):
        """Do not send a user's task until the executor confirms the choice."""
        monotonic = getattr(self, '_monotonic', time.monotonic)
        deadline = monotonic() + 5
        routed = self._relay_machine_names(mode) is not None
        detail = {}
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                detail = await asyncio.wait_for(session_ops.fetch_session_detail(client, sid), remaining)
                if routed and (detail.get('thinking') is True or (detail.get('agentState') or {}).get('requests')):
                    raise SessionTransitionBlocked('会话仍在执行、等待审批或状态未知，本次请求未发送；旧任务保留')
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                machine_matches = await asyncio.wait_for(
                    self._session_matches_relay_machine(client, detail, mode), remaining)
            except asyncio.TimeoutError:
                if routed:
                    raise SessionTransitionBlocked('执行器状态确认超时，本次请求未发送；旧会话保留')
                break
            except SessionTransitionBlocked:
                raise
            except Exception as exc:
                if routed:
                    raise SessionTransitionBlocked('无法确认执行器状态，本次请求未发送；旧会话保留') from exc
                raise
            if self._session_uses_defaults(detail) and machine_matches and (not routed or detail.get('thinking') is False):
                return detail
            await asyncio.sleep(min(.5, remaining))
        if routed and detail.get('thinking') is not False:
            raise SessionTransitionBlocked('执行器任务状态尚未确认，本次请求未发送；旧会话保留')
        raise CodexTurnError('执行器尚未确认所选模型、推理设置与运行器，本次请求未发送；请核对配置后继续')

    def _relay_machine_names(self, mode=None):
        variable = getattr(self, '_panel_profile', None)
        profile = variable.get() if variable else {}
        if mode == 'pc_admin' or not profile.get('runtimeModelId'):
            return None
        names = profile.get('eligibleMachineNames')
        if not isinstance(names, list) or not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise RuntimeError('模型中继运行器配置缺失，未回退到其他机器')
        return names

    @staticmethod
    def _machine_names(machine):
        return {str(machine.get('hostname') or ''), str(machine.get('name') or ''),
                str((machine.get('metadata') or {}).get('host') or '')} - {''}

    async def _session_matches_relay_machine(self, client, detail, mode=None):
        names = self._relay_machine_names(mode)
        if names is None:
            return True
        metadata = detail.get('metadata') or {}
        host, machine_id = metadata.get('host'), metadata.get('machineId')
        if host not in names or not machine_id:
            return False
        machines = await session_ops.fetch_machines(client)
        return any(machine.get('id') == machine_id
                   and (machine.get('metadata') or {}).get('host') == host
                   for machine in machines)

    def _session_uses_defaults(self, detail: dict) -> bool:
        return (
            str(detail.get("model") or "")
            == str(self._runtime_setting("model", "gpt-5.6-sol"))
            and str(detail.get("modelReasoningEffort") or "")
            == str(self._runtime_setting("reasoning_effort", "max"))
        )

    async def _invalidate_session(self, client, sid: str) -> tuple[bool, str]:
        """Abort and archive a session, reporting partial cleanup as failure."""
        failures = []
        try:
            abort_ok, abort_message = await session_ops.abort_session(client, sid)
            if not abort_ok:
                failures.append(f"abort: {abort_message}")
        except Exception as exc:
            failures.append(f"abort: {exc}")
        try:
            archive_ok, archive_message = await session_ops.archive_session(client, sid)
            if not archive_ok:
                failures.append(f"archive: {archive_message}")
        except Exception as exc:
            failures.append(f"archive: {exc}")
        if failures:
            return False, "; ".join(failures)
        return True, "session aborted and archived"

    async def _select_machine(self, client, mode: str, preferred_name: str = "") -> dict:
        machines = await session_ops.fetch_machines(client)
        relay_names = self._relay_machine_names(mode)
        configured = relay_names if relay_names is not None else (
            [preferred_name or self.config.get("pc_admin_machine_name", "pc-admin")]
            if mode == "pc_admin"
            else [self.config.get("admin_machine_name", "server-admin")]
            if mode == "server"
            else [
                self.config.get("pc_machine_name", "qq-pc"),
                self.config.get("public_machine_name", "qq-public"),
            ]
        )
        expected_names = list(relay_names) if relay_names is not None else []
        if relay_names is None:
            for value in configured:
                values = value if isinstance(value, (list, tuple)) else re.split(r"[,;\s]+", str(value or ""))
                for name in values:
                    name = str(name).strip()
                    if name and name not in expected_names:
                        expected_names.append(name)

        for expected in expected_names:
            for machine in machines:
                names = {(machine.get('metadata') or {}).get('host')} if relay_names is not None else self._machine_names(machine)
                if expected in names:
                    return machine
        if mode == "server" and relay_names is None:
            root_machines = [m for m in machines if (m.get("metadata") or {}).get("homeDir") == "/root"]
            if len(root_machines) == 1:
                return root_machines[0]
        available = ", ".join(str((m.get("metadata") or {}).get("host") or m.get("id", "")[:8]) for m in machines)
        expected_label = " / ".join(expected_names) or mode
        raise RuntimeError(f"找不到 {expected_label} HAPI 运行器；在线: {available or '无'}")

    async def _upload_sources(self, client, sid: str, sources: list[dict]) -> list[dict]:
        result = []
        seen = {}
        for source in sources:
            # Scoped documents are read/downloaded by ID. Avoid a second full
            # Base64 copy and HAPI's smaller JSON upload ceiling (50 MiB).
            mime=source.get('mimeType') or mimetypes.guess_type(str(source.get('name') or source.get('path') or ''))[0] or ''
            if source.get('_attachment_id') and not mime.startswith('image/') and str(source.get('componentType','')).lower()!='image':
                continue
            try:
                raw, filename, mime_type = await self._read_source(source)
                digest = hashlib.sha256(raw).hexdigest()
                if digest in seen:
                    seen[digest].setdefault('source_ids', []).append(source.get('_attachment_id', ''))
                    continue
                if len(result) >= 48:
                    raise ValueError('attachment batch exceeds 48 unique files')
                payload = {
                    "filename": filename,
                    "content": base64.b64encode(raw).decode("ascii"),
                    "mimeType": mime_type,
                }
                response = await client.post(f"/api/sessions/{sid}/upload", json=payload)
                try:
                    data = await response.json(content_type=None)
                    if not response.ok or not data.get("success") or not data.get("path"):
                        raise RuntimeError(data.get("error") or f"HTTP {response.status}")
                finally:
                    response.release()
                receipt = {
                    "id": str(uuid.uuid4()),
                    "filename": filename,
                    "mimeType": mime_type,
                    "size": len(raw),
                    "path": data["path"],
                    "sha256": digest,
                    "source_ids": [source.get('_attachment_id', '')],
                }
                result.append(receipt)
                seen[digest] = receipt
            except Exception as exc:
                raise CodexTurnError(f'附件读取或上传失败（第 {len(result)+1} 项），未提交不完整任务：{type(exc).__name__}') from exc
        return result

    async def _read_source(self, source: dict) -> tuple[bytes, str, str]:
        kind = source.get("kind")
        name = str(source.get("name") or "attachment")
        if kind == "path":
            path = str(source.get("path") or "")
            size = os.path.getsize(path)
            if size > self.max_file_bytes:
                raise ValueError("attachment exceeds size limit")
            raw = await asyncio.to_thread(self._read_local_file, path)
            name = source.get("name") or os.path.basename(path)
            mime = source.get("mimeType") or mimetypes.guess_type(name)[0] or "application/octet-stream"
            return raw, str(name), str(mime)
        if kind == "url" and self._http:
            url = str(source.get("url") or "")
            async with self._http.get(url, allow_redirects=True) as response:
                response.raise_for_status()
                if response.content_length and response.content_length > self.max_file_bytes:
                    raise ValueError("attachment exceeds size limit")
                raw = await read_stream_limited(response.content, self.max_file_bytes)
                name = source.get("name") or url.split("?", 1)[0].rsplit("/", 1)[-1] or "attachment"
                mime = source.get("mimeType") or response.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0]
                return raw, str(name), str(mime)
        raise ValueError("unsupported attachment source")

    @staticmethod
    def _read_local_file(path: str) -> bytes:
        with open(path, "rb") as handle:
            return handle.read()

    async def _wait_for_final(
        self,
        client,
        sid: str,
        baseline: int,
        mode: str,
        task: dict | None = None,
        *, correction_readonly: bool = False,
    ) -> str:
        inactivity_timeout = max(30, int(self.config.get("response_timeout", 300)))
        monotonic = getattr(self, "_monotonic", time.monotonic)
        handled_requests: set[str] = set()
        stable_text = ""
        stable_count = 0
        saw_thinking = False
        started_at = monotonic()
        last_activity_at = started_at
        last_heartbeat = started_at
        last_seen_seq = baseline
        saw_execution = False
        inactive_since = None
        transport_lost_at = None

        async def wait_for_read_connection(exc):
            nonlocal transport_lost_at, inactive_since
            # Only retry the two read-only polls below. A lost response to a
            # submission or approval must never cause that operation to replay.
            if isinstance(exc, aiohttp.ClientSSLError):
                raise exc
            now = monotonic()
            if transport_lost_at is None:
                transport_lost_at = now
                await self._observe(phase='recovering', recoveryStartedAt=time.time())
            inactive_since = None  # No offline inference while reads are unavailable.
            if (now - transport_lost_at >= min(90, inactivity_timeout)
                    or now - last_activity_at >= inactivity_timeout):
                raise CodexTurnError('执行器连接中断，等待恢复超时；已有操作未重发，请先核对任务执行状态') from exc
            await asyncio.sleep(1)

        while True:
            try:
                detail = await session_ops.fetch_session_detail(client, sid)
            except (asyncio.TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError) as exc:
                await wait_for_read_connection(exc)
                continue
            thinking = bool(detail.get("thinking", False))
            saw_thinking = saw_thinking or thinking
            requests = (detail.get("agentState") or {}).get("requests") or {}
            for rid, request in requests.items():
                if rid in handled_requests:
                    continue
                handled_requests.add(rid)
                decision = ('deny',None) if correction_readonly and 'qq_context' not in json.dumps(request) else await self.permission_callback(mode, sid, rid, request)
                if decision[0] == "approve":
                    await session_ops.approve_permission(client, sid, rid)
                elif decision[0] == "answer":
                    await session_ops.approve_permission(client, sid, rid, answers=decision[1])
                else:
                    await session_ops.deny_permission(client, sid, rid)

            try:
                messages = await session_ops.fetch_messages(client, sid, limit=100)
            except (asyncio.TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError) as exc:
                await wait_for_read_connection(exc)
                continue
            if transport_lost_at is not None:
                transport_lost_at = None
                await self._observe(phase='executing', recoveryStartedAt=None)
            new_messages = [m for m in messages if int(m.get("seq", 0)) > baseline]
            # Remember execution even after its messages leave the 100-item page.
            if new_messages and min(int(m.get("seq", 0)) for m in new_messages) > last_seen_seq + 1:
                saw_execution = True  # Incomplete history cannot prove replay is safe.
            saw_execution = saw_execution or self._has_execution(new_messages)
            unseen_messages = [
                m for m in new_messages if int(m.get("seq", 0)) > last_seen_seq
            ]
            await self._observe_messages(sid, unseen_messages)
            self._raise_turn_failure(new_messages, allow_retry=not saw_execution)
            text = self._best_agent_text(new_messages)
            ready_after = self._has_ready_after_reply(new_messages)
            now = monotonic()
            if detail.get('active') is False:
                inactive_since = now if inactive_since is None else inactive_since
            else:
                inactive_since = None
            if unseen_messages:
                last_seen_seq = max(int(m.get("seq", 0)) for m in unseen_messages)
                if self._has_progress(unseen_messages):last_activity_at = now
            if thinking and now - last_heartbeat >= 30:
                elapsed = int(now - started_at)
                await self._report_progress(mode, task, f"Codex 仍在处理，已运行 {elapsed} 秒")
                last_heartbeat = now
            if text:
                if text == stable_text:
                    stable_count += 1
                else:
                    stable_text, stable_count = text, 0
                if not thinking and ready_after:
                    await self._observe(terminalSeq=max(int(m.get('seq',0)) for m in new_messages))
                    await self._observe(phase='awaiting_delivery', terminalObservedAt=time.time())
                    return text
            elif detail.get('thinking') is False and not requests and new_messages:
                # A terminal event can follow tool-delivered replies without a
                # final assistant message. Let the inbox verify receipts and, if
                # needed, do one read-only finalization instead of waiting 5 min.
                last=max(new_messages,key=lambda m:int(m.get('seq',0)))
                inner=(last.get('content') or {}).get('content') or {}
                if isinstance(inner,dict) and inner.get('type')=='event' and (inner.get('data') or {}).get('type')=='ready':
                    await self._observe(terminalSeq=int(last.get('seq',0)))
                    return ''
            if inactive_since is not None and now - inactive_since >= 5:
                raise CodexTurnError('Codex 执行器已离线，本轮未完成')
            if now - last_activity_at >= inactivity_timeout:
                raise TimeoutError(
                    f"Codex produced no new output for {inactivity_timeout} seconds"
                )
            await asyncio.sleep(1)

    @staticmethod
    def _has_progress(messages):
        for message in messages:
            inner=(message.get('content') or {}).get('content') or {}
            if not isinstance(inner,dict):continue
            kind=(inner.get('data') or {}).get('type')
            if kind in ('message','tool-call','tool-call-result','reasoning','thinking','ready'):
                return True
        return False

    @staticmethod
    def _has_execution(messages: list[dict]) -> bool:
        for item in messages:
            content = item.get("content") or {}
            if content.get("role") not in ("agent", "assistant"):
                continue
            inner = content.get("content") or {}
            if not isinstance(inner, dict):
                return True
            if inner.get("type") == "event":
                continue
            if inner.get("type") == "codex" and (inner.get("data") or {}).get("type") in (
                "reasoning", "thinking", "token_count", "thread_goal_cleared", "thread_goal_updated",
            ):
                # Codex emits bookkeeping before a rejected model request.
                # These events do not execute tools or deliver a user reply.
                continue
            return True
        return False

    @staticmethod
    def _raise_turn_failure(messages: list[dict], *, allow_retry: bool = True) -> None:
        for item in messages:
            content = item.get("content") or {}
            if content.get("role") not in ("agent", "assistant"):
                continue
            inner = content.get("content") or {}
            if not isinstance(inner, dict) or inner.get("type") != "event":
                continue
            data = inner.get("data") or {}
            message = data.get("message")
            if data.get('type')=='message' and message in ('Aborted by user','Process exited unexpectedly'):
                raise CodexTurnError('执行被中断，已保留请求；未确认任何任务完成')
            if data.get("type") != "message" or not isinstance(message, str) or not message.startswith("Task failed:"):
                continue
            incompatible = False
            try:
                error = json.loads(message.partition(":")[2].strip()).get("error") or {}
                incompatible = (
                    error.get("type") == "invalid_request_error"
                    and error.get("code") == "array_above_max_length"
                    and re.fullmatch(r"input\[\d+\]\.content", str(error.get("param") or "")) is not None
                )
                # Some compatible providers reject oversized or stale history
                # with an unqualified InvalidParameter. Try one clean session
                # only before this turn has produced any observable action.
                incompatible = incompatible or (
                    error.get("code") == "InvalidParameter"
                    and error.get("type") == "BadRequest"
                    and not error.get("param")
                )
            except (ValueError, AttributeError, TypeError):
                pass
            # A terminal 429 already exhausted the executor's retries. Re-sending
            # after another 30/60 seconds ties up the only scope slot and repeats
            # an expensive request without evidence that the quota has recovered.
            rate_limited = bool(re.search(r'\b429\b|frequency.limit|rate.limit|too many requests', message, re.I))
            temporary = bool(re.search(r"\b(?:502|503|504)\b", message)) and not rate_limited
            permanent = bool(re.search(r"insufficient.?quota|quota.{0,30}(?:exceed|exhaust|not enough)|no available channel|no access to model", message, re.I))
            raise CodexTurnError(
                message, incompatible_history=incompatible and allow_retry and not CodexBridgeRuntime._has_execution(messages),
                history_rejected=incompatible,
                retryable=allow_retry and temporary and not permanent and not CodexBridgeRuntime._has_execution(messages),
            )

    async def _report_progress(self, mode: str, task: dict | None, text: str):
        if mode != "pc_admin" or not task or not self.progress_callback:
            return
        try:
            await self.progress_callback(task, text)
        except Exception:
            logger.warning("Failed to report admin Codex progress")

    @staticmethod
    def _codex_message(content: dict) -> str | None:
        if not isinstance(content, dict) or content.get("role") not in ("agent", "assistant"):
            return None
        inner = content.get("content")
        if isinstance(inner, dict) and inner.get("type") == "codex":
            data = inner.get("data") or {}
            if data.get("type") == "message" and isinstance(data.get("message"), str):
                return data["message"].strip()
            # Codex tool calls (notably CodexPermission), tool results, reasoning,
            # and lifecycle events are internal turn state. The connector's
            # formatter renders them for diagnostics, but they are not QQ replies.
            return None
        text = formatters.extract_text_preview(content, max_len=0)
        if text and not text.startswith(("🛠️", "[System]", "[Summary]")):
            return text.strip()
        return None

    @classmethod
    def _best_agent_text(cls, messages: list[dict]) -> str:
        candidates = []
        for message in sorted(messages, key=lambda item: int(item.get("seq", 0))):
            text = cls._codex_message(message.get("content") or {})
            if text:
                candidates.append(text)
        return candidates[-1] if candidates else ""

    @staticmethod
    def _has_ready_after_reply(messages: list[dict]) -> bool:
        last_reply, last_ready = -1, -1
        for message in sorted(messages, key=lambda item: int(item.get("seq", 0))):
            content = message.get("content") or {}
            if CodexBridgeRuntime._codex_message(content):
                last_reply=int(message.get('seq',0))
            inner = content.get("content") if isinstance(content, dict) else None
            if isinstance(inner, dict) and inner.get("type") == "event":
                if (inner.get("data") or {}).get("type") == "ready":
                    last_ready=int(message.get('seq',0))
        return last_reply>=0 and last_ready>last_reply

    @staticmethod
    def parse_output(raw: str, workspace: str) -> BridgeResult:
        replies = [match.strip() for match in QQ_REPLY_RE.findall(raw) if match.strip()]
        text = "\n".join(replies).strip()
        if not text:
            text = QQ_REPLY_RE.sub("", raw)
        image_paths = IMAGE_RE.findall(raw)[:4]
        file_paths = FILE_RE.findall(raw)[:4]
        text = IMAGE_RE.sub("", FILE_RE.sub("", text))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

        def safe_paths(values):
            result = []
            root = posixpath.normpath(workspace)
            for value in values:
                candidate = value.strip()
                if not candidate:
                    continue
                if not candidate.startswith("/"):
                    candidate = posixpath.join(root, candidate)
                candidate = posixpath.normpath(candidate)
                try:
                    if posixpath.commonpath([root, candidate]) != root:
                        continue
                except ValueError:
                    continue
                if candidate not in result:
                    result.append(candidate)
            return result

        return BridgeResult(text=text, images=safe_paths(image_paths), files=safe_paths(file_paths))
