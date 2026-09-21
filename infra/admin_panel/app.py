"""Authenticated management API. The QQ ledger remains the source of task truth."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

from .integrations import Connections, response_json, validate_url
from .projection import LedgerProjection, decode, safe
from .state import ApiFailure, PanelState, now_iso

PREFIX = '/admin/api/v1'
COOKIE = 'qq_panel_session'
LOG = logging.getLogger('qq-admin-panel')


async def body(request):
    if request.content_type != 'application/json':
        raise ApiFailure(415, 'JSON_REQUIRED', '请求必须使用 application/json')
    try:
        value = await request.json()
    except (ValueError, UnicodeError):
        raise ApiFailure(400, 'INVALID_JSON', 'JSON 格式无效')
    if not isinstance(value, dict):
        raise ApiFailure(400, 'INVALID_JSON', '请求必须是 JSON 对象')
    return value


def expected(draft):
    value = draft.get('expectedVersion')
    if type(value) is not int or value < 1:
        raise ApiFailure(400, 'VERSION_REQUIRED', '修改操作必须携带有效 expectedVersion')
    return value


def field(draft, key, limit, required=True):
    value = draft.get(key, '')
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ApiFailure(400, 'INVALID_FIELD', f'{key} 内容无效或超过长度限制')
    return value.strip()


class Panel:
    def __init__(self, config):
        self.config = config
        self.state = PanelState(config['stateDir'], config['bridgeDb'])
        self.ledger = LedgerProjection(self.state)
        self.connections = Connections(self.state, self.bridge_config)
        self.started = time.time()
        self.health_cache = (0, [])
        self.jobs = set()
        self.state.recover()
        self.publish_profiles()

    def bridge_config(self):
        return json.loads(Path(self.config['bridgeConfig']).read_text(encoding='utf-8-sig'))

    def publish_profiles(self):
        """Atomic handoff contains model choices only, never provider credentials."""
        if not self.config.get('runtimeEnabled'):
            return
        directory=Path(self.config['bridgeDb']).parent/'admin-panel'
        directory.mkdir(mode=0o700,exist_ok=True)
        target=directory/'runtime-profiles.json'
        data=dict(nativeProviderId=self.config.get('nativeProviderId'),nativeHarnesses=self.config.get('nativeHarnesses', []),profiles={p['scope']:p for p in self.state.list('profile') if p['scope'] in ('admin','public')})
        temporary=target.with_suffix('.tmp')
        temporary.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        temporary.chmod(0o600)
        os.replace(temporary,target)

    def observed_profiles(self):
        result=self.state.list('profile')
        for profile in result:
            path=Path(self.config['bridgeDb']).parent/'admin-panel'/('applied-'+profile['scope']+'.json')
            try:
                ack=json.loads(path.read_text())
            except (OSError,ValueError):
                ack={}
            profile['effectiveSessionModelId']=ack.get('modelId')
            profile['effectiveSessionHarnessId']=ack.get('harnessId')
            profile['applicationStatus']='effective' if ack.get('profileVersion')==profile['version'] else 'future_only'
        return result

    async def login(self, request):
        self.state.check_login_limit(request['client_ip'])
        draft = await body(request)
        username = field(draft, 'username', 120)
        field(draft, 'password', 1000)
        password = draft['password']
        code = field(draft, 'code', 6, False)
        if code and not re.fullmatch(r'\d{6}', code):
            raise ApiFailure(400, 'TOTP_INVALID', '请输入六位动态验证码；恢复码请在 AstrBot 原登录页使用')
        async with self.connections.http.post(self.config.get('authUrl', 'http://127.0.0.1:6185/api/auth/login'),
                                             json=dict(username=username, password=password, code=code), allow_redirects=False) as upstream:
            result = await response_json(upstream)
            data = result.get('data') or {}
            if upstream.status != 200 or result.get('status') != 'ok' or not data.get('token') or data.get('username') != username:
                self.state.audit(username, 'login', status='rejected', ip=request['client_ip'])
                if data.get('totp_required'):
                    raise ApiFailure(401, 'TOTP_REQUIRED', '账号已开启双重验证，请输入动态验证码')
                raise ApiFailure(401, 'LOGIN_FAILED', '用户名、密码或动态验证码不正确')
            if data.get('change_pwd_hint') or data.get('password_upgrade_required'):
                raise ApiFailure(403, 'ACCOUNT_SETUP_REQUIRED', '请先在 AstrBot 管理页完成账号密码升级')
        token, csrf = self.state.create_session(username)
        response = web.json_response(dict(authenticated=True, csrfToken=csrf))
        response.set_cookie(COOKIE, token, httponly=True, secure=self.config.get('secureCookies', True),
                            samesite='Strict', max_age=8*3600, path=PREFIX)
        self.state.audit(username, 'login', ip=request['client_ip'])
        return response

    async def logout(self, request):
        self.state.logout(request.cookies.get(COOKIE, ''))
        response = web.json_response(dict(authenticated=False))
        response.del_cookie(COOKIE, path=PREFIX)
        return response

    async def bootstrap(self, request):
        return web.json_response(dict(instance=dict(id='qq-agent-production', name='QQ Agent', version='1.1.0', environment='production', uptimeSeconds=int(time.time()-self.started)),
            mode='live', role='admin', csrfToken=request['session']['csrf'], observedAt=now_iso(),
            capabilities=dict(canMutateTasks=True, canManageProviders=True, canManageProfiles=True, canManageKnowledge=True, canOperateBridge=False, canManageSystem=False)))

    async def nodes(self):
        if self.health_cache[0] > time.time()-10:
            return self.health_cache[1]
        async def one(scope, name, category):
            status, sessions, reason = 'unknown', [], ''
            try:
                data = await self.connections.hapi(scope, 'GET', '/api/sessions')
                sessions = data.get('sessions', [])
                if not isinstance(sessions, list):
                    raise ValueError('invalid sessions')
                status = 'healthy'
            except (ApiFailure, aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                status, reason = 'offline', '执行器接口未能通过当前探测'
            return dict(id=scope, name=name, category=category, status=status, lastSampleTime=now_iso(), ipAddress='', hostname='服务器', activeSessions=sum(bool(s.get('active')) for s in sessions), maxConcurrency=1, capabilities=['tasks','chat'] if status=='healthy' else [], currentProject=reason, osInfo='Linux', version='')
        nodes = await asyncio.gather(one('admin', '管理员执行器', 'server_admin'), one('public', '公共隔离执行器', 'public_slot'))
        self.health_cache = (time.time(), nodes)
        return nodes

    async def overview(self, request):
        tasks = self.ledger.tasks()
        active = [t for t in tasks if t['executionStatus'] in ('pending','running','waiting','blocked','recovering','delegated')]
        actions = [dict(id=t['id'], type='delivery_unknown' if t['deliveryStatus']=='unknown' else 'stale_worker', title=t['title'], description='任务需要检查：'+t['executionStatus'], taskId=t['id'], severity='medium', createdAt=t['updatedAt'], actionLabel='查看任务', actionType='view_task') for t in tasks if t['executionStatus'] in ('blocked','failed') or t['executionStatus']=='completed' and t['deliveryStatus']=='unknown']
        nodes = await self.nodes()
        return web.json_response(dict(counts=dict(activeTasks=len(active), actionRequired=len(actions), todayTasksTotal=sum(t['createdAt'][:10]==now_iso()[:10] for t in tasks), activeConversations=len(self.ledger.conversations()), registeredProviders=len(self.state.list('provider')), healthyNodes=sum(n['status']=='healthy' for n in nodes)), actionItems=actions, activeTasks=active[:30], componentHealth=[dict(name=n['name'], status=n['status'], lastCheckTime=n['lastSampleTime'], summary='接口实时探测；不代表每个历史会话都在执行') for n in nodes], observedAt=now_iso()))

    async def tasks(self, request):
        return web.json_response(self.ledger.tasks(task_id=request.match_info['id']) if 'id' in request.match_info else self.list_response(self.ledger.tasks(request.query)))

    async def conversations(self, request):
        return web.json_response(self.ledger.conversations(request.match_info['id']) if 'id' in request.match_info else self.list_response(self.ledger.conversations()))

    async def devices(self, request):
        return web.json_response(dict(nodes=await self.nodes(), keepAwakeLease=dict(known=False, active=False, holder='', grantedAt='', expiresAt='', remainingMinutes=0, leaseId='', reason='面板尚未取得电脑亮屏租约遥测；此处不代表电脑已释放亮屏请求'), screenshotCapability=dict(availableInDemo=False, liveRequiresBridge=True, reason='电脑截图与电源控制未在本面板启用'), observedAt=now_iso()))

    async def providers(self, request):
        if request.method == 'GET':
            return web.json_response(self.list_response(self.state.list('provider')))
        draft = await body(request)
        item_id = request.match_info.get('id')
        old = self.state.get('provider', item_id) if item_id else None
        if old:
            expected(draft)
        merged = {**(old or {}), **draft}
        endpoint = validate_url(merged.get('baseUrl',''), bool(old and old.get('trustedLocalEndpoint') and merged.get('baseUrl')==old['baseUrl']))
        protocol = merged.get('protocol')
        if protocol not in ('openai_compatible','anthropic','google_gemini','custom'):
            raise ApiFailure(400,'INVALID_PROTOCOL','服务商协议无效')
        key = field(draft, 'apiKey', 8192, False)
        if old and old['id']==self.config.get('nativeProviderId') and (old['baseUrl']!=endpoint or old['protocol']!=protocol or key):
            raise ApiFailure(422,'NATIVE_PROVIDER_MANAGED','当前生产服务商由执行器管理；入口和凭据变更需要同步更新执行器，面板不会只改展示值')
        if old and (old['baseUrl']!=endpoint or old['protocol']!=protocol) and not key:
            raise ApiFailure(400,'CREDENTIAL_ORIGIN_CHANGED','更换地址或协议时需要重新输入密钥')
        item_id = item_id or uuid.uuid4().hex
        clean = dict(label=field(merged,'label',120), baseUrl=endpoint, protocol=protocol, websiteUrl=field(merged,'websiteUrl',1000,False), credentialRef='vault:'+item_id,
                     credentialStatus='untested' if key else old['credentialStatus'] if old else 'missing', discoveredModelsCount=old.get('discoveredModelsCount',0) if old else 0,
                     createdAt=old['createdAt'] if old else now_iso(), trustedLocalEndpoint=bool(old and old.get('trustedLocalEndpoint') and old['baseUrl']==endpoint))
        if clean['websiteUrl']:
            validate_url(clean['websiteUrl'])
        result = self.state.put('provider', item_id, clean, expected=draft.get('expectedVersion') if old else None, secret=key or None, create=not old)
        self.audit(request, 'provider.save', item_id)
        return web.json_response(result)

    async def discover(self, request):
        result = await self.connections.discover(await body(request))
        self.audit(request, 'provider.discover')
        return web.json_response(result)

    async def harnesses(self, request):
        nodes = await self.nodes()
        ready = any(n['status']=='healthy' for n in nodes)
        items = [dict(id='codex', name='Codex', availability='ready' if ready else 'not_connected', acceptedProtocols=['openai_compatible'], capabilities=['chat','tools','attachments','steer'], nodes=[n['id'] for n in nodes if n['status']=='healthy'], description='当前 QQ 生产执行链', unavailableReason='' if ready else 'HAPI 入口不可达')]
        for hid, title, binary, protocols in [('claude-code','Claude Code','claude',['anthropic']),('deepseek-harness','DeepSeek Harness','dsh',['openai_compatible'])]:
            installed = bool(shutil.which(binary))
            connected = False
            if hid in self.config.get('nativeHarnesses', []):
                try:
                    connection=json.loads((Path(self.config['stateDir'])/'native-connection.json').read_text())
                    async with self.connections.http.get(connection['endpoint']+'/health',headers={'Authorization':'Bearer '+connection['token']}) as response:
                        health=await response_json(response)
                        connected=response.status==200 and health.get('harnesses',{}).get(hid,False)
                except Exception:
                    pass
            items.append(dict(id=hid,name=title,availability='ready' if connected else 'not_connected' if installed else 'not_installed',acceptedProtocols=protocols,capabilities=['chat','tools','followups'] if connected else [],nodes=['native-worker'] if connected else [],description='隔离执行，通过任务授权的 QQ MCP 访问工具；插入消息通过收件箱读取',unavailableReason='' if connected else 'QQ 原生执行服务未连接'))
        return web.json_response(self.list_response(items))

    def validate_profile(self, draft):
        errors = {}
        provider = self.state.get('provider', draft.get('providerId',''), False)
        if not provider:
            errors['providerId'] = '服务商不存在'
        if not isinstance(draft.get('modelId'), str) or not re.fullmatch(r'[A-Za-z0-9_.:/\[\]@+\-]{1,250}', draft.get('modelId','')):
            errors['modelId'] = '请输入有效模型 ID'
        protocols = {'codex':['openai_compatible'], 'claude-code':['anthropic'], 'deepseek-harness':['openai_compatible']}
        if draft.get('harnessId') not in protocols:
            errors['harnessId'] = '不支持的 Harness'
        elif provider and provider['protocol'] not in protocols[draft['harnessId']]:
            errors['harnessId'] = '服务商协议与 Harness 不兼容'
        elif draft.get('harnessId')!='codex' and draft.get('harnessId') not in self.config.get('nativeHarnesses', []):
            errors['harnessId']='服务器的该 Harness 尚未完成 QQ 任务适配，不能作为默认执行器'
        if draft.get('harnessId')=='codex' and provider and provider['id']!=self.config.get('nativeProviderId'):
            errors['providerId']='当前 Codex 节点使用原生产服务商；新服务商可保存和发现模型，执行器连接验证通过后才能切换'
        if not self.config.get('runtimeEnabled'):
            errors['harnessId']='运行时配置接收器尚未启用'
        if draft.get('reasoningEffort') not in (None,'low','medium','high','xhigh','max','ultra'):
            errors['reasoningEffort'] = '推理等级无效'
        if draft.get('harnessId')=='deepseek-harness' and draft.get('reasoningEffort') not in (None,'low','high','max'):
            errors['reasoningEffort']='DSH 支持 low / high / max；可关闭推理'
        if draft.get('harnessId')=='claude-code' and draft.get('reasoningEffort') not in (None,'low','medium','high','xhigh','max'):
            errors['reasoningEffort']='Claude Code 支持 low / medium / high / xhigh / max'
        if draft.get('harnessId')!='deepseek-harness' and draft.get('enableReasoning') is False:
            errors['reasoningEffort']='当前 Codex 适配器需要明确推理等级，暂不支持此关闭选项'
        return dict(compatible=not errors, warnings=['配置仅作用于新轮次；已有任务使用开始时的配置快照'], fieldErrors=errors)

    async def profiles(self, request):
        if request.method=='GET':
            return web.json_response(self.list_response(self.observed_profiles()))
        draft=await body(request)
        if request.match_info.get('id') is None:
            return web.json_response(self.validate_profile(draft))
        pid=request.match_info['id']
        old=self.state.get('profile',pid)
        expected(draft)
        merged={**old, **{k:v for k,v in draft.items() if k in ('providerId','modelId','harnessId','enableReasoning','reasoningEffort')}}
        validation=self.validate_profile(merged)
        if not validation['compatible']:
            raise ApiFailure(422,'PROFILE_INCOMPATIBLE','；'.join(validation['fieldErrors'].values()))
        # Runtime acknowledgement is separate from a successful settings write.
        merged.update(applicationStatus='future_only', effectiveSessionHarnessId=old.get('effectiveSessionHarnessId'), effectiveSessionModelId=old.get('effectiveSessionModelId'))
        result=self.state.put('profile',pid,merged,expected=draft['expectedVersion'])
        self.publish_profiles()
        self.audit(request,'profile.save',pid)
        return web.json_response(result)

    async def knowledge(self, request):
        if request.method=='GET':
            return web.json_response(self.list_response(self.ledger.knowledge(request.query)))
        draft=await body(request)
        item_id=request.match_info.get('id')
        with self.state.bridge(writable=True) as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM knowledge_entries WHERE id=?',(item_id,)).fetchone() if item_id else None
            if item_id and not old:
                raise ApiFailure(404,'KNOWLEDGE_NOT_FOUND','资料不存在')
            if old and expected(draft)!=old['version']:
                raise ApiFailure(409,'VERSION_CONFLICT','资料已变更，请刷新后再修改')
            if request.method=='DELETE':
                # Preserve version history for audit; never delete the original history.
                db.execute('DELETE FROM knowledge_entries WHERE id=?',(item_id,))
                result=dict(id=item_id,success=True)
            else:
                title,content=field(draft,'title',160),field(draft,'content',20000)
                scope=draft.get('scope','global')
                if old:
                    umo=old['umo']
                    previous=decode(old['value'],{})
                    oldscope=previous.get('_panel',{}).get('scope','group_specific') if isinstance(previous,dict) else 'group_specific'
                    if scope!=oldscope:
                        raise ApiFailure(422,'KNOWLEDGE_SCOPE_LOCKED','已有会话记忆不能通过改标签跨会话共享')
                elif scope=='global':
                    # Separate namespace; global UI library is not implicitly injected into group tasks.
                    umo='panel:global'
                else:
                    raise ApiFailure(422,'KNOWLEDGE_SCOPE_REQUIRED','新建群资料需要明确会话；目前请从现有会话资料编辑')
                tags=draft.get('tags',[])
                if not isinstance(tags,list) or len(tags)>30 or any(not isinstance(t,str) or len(t)>60 for t in tags):
                    raise ApiFailure(400,'INVALID_TAGS','资料标签无效')
                encoded=json.dumps(dict(content=content,_panel=dict(scope=scope,kind=draft.get('kind','snippet'),source='manual',tags=tags)),ensure_ascii=False)
                item_id=item_id or uuid.uuid4().hex
                v=old['version']+1 if old else 1
                if old:
                    db.execute('UPDATE knowledge_entries SET title=?,value=?,source=?,version=?,updated_at=? WHERE id=?',(title,encoded,'管理面板',v,time.time(),item_id))
                else:
                    db.execute('INSERT INTO knowledge_entries VALUES(?,?,?,?,?,?,?,?,?)',(item_id,umo,title,'fact',encoded,'管理面板',request['session']['actor'],v,time.time()))
                db.execute('INSERT INTO knowledge_versions VALUES(?,?,?,?,?)',(item_id,v,encoded,'管理面板',time.time()))
                result=None
        self.audit(request,'knowledge.'+request.method.lower(),item_id)
        return web.json_response(result or next(k for k in self.ledger.knowledge() if k['id']==item_id))

    async def task_action(self, request):
        draft=await body(request)
        task_id=request.match_info['id']
        current=self.ledger.tasks(task_id=task_id)
        action=draft.get('action')
        payload=dict(taskId=task_id,action=action,expectedVersion=expected(draft),turnId=draft.get('turnId'),actor=request['session']['actor'])
        # An existing request is returned before checking the now-changed task version.
        try:
            old=self.state.operation(draft.get('requestId',''))
        except ApiFailure:
            old=None
        if old:
            op,_=self.state.reserve_operation(draft.get('requestId'),payload)
            return web.json_response(op)
        if current['version']!=draft['expectedVersion']:
            raise ApiFailure(409,'VERSION_CONFLICT','任务状态已变更，请刷新后重试')
        if action not in current['allowedActions'] or action != 'reconcile':
            raise ApiFailure(422,'ACTION_UNAVAILABLE','当前状态不支持此操作')
        record=self.ledger.task_record(task_id)
        if record['backend']!='hapi':
            raise ApiFailure(422,'ACTION_UNAVAILABLE','当前任务不属于服务器执行器')
        if action=='stop' and (not draft.get('turnId') or draft['turnId']!=record['turn_id']):
            raise ApiFailure(409,'TURN_CHANGED','活动轮次已变更；未发送终止命令')
        op,new=self.state.reserve_operation(draft.get('requestId'),payload)
        if new:
            scope='public' if record['mode']=='normal' else 'admin'
            try:
                sid=quote(record['session_id'],safe='')
                await self.connections.hapi(scope,'POST' if action=='stop' else 'GET','/api/sessions/'+sid+('/abort' if action=='stop' else ''),{} if action=='stop' else None)
                # Abort acceptance is not proof of a terminal QQ task. Keep ledger untouched.
                op=self.state.finish_operation(op['id'],'confirmed','执行器已接受中断；任务终态以账本后续记录为准' if action=='stop' else '执行器查询成功；未据此改写任务完成或送达状态')
                self.audit(request,'task.'+action,task_id)
            except (ApiFailure,aiohttp.ClientError,asyncio.TimeoutError):
                op=self.state.finish_operation(op['id'],'unknown','执行结果未确认；没有重发命令，也没有改写任务状态')
        return web.json_response(op)

    async def operation(self, request):
        return web.json_response(self.state.operation(request.match_info['id']))

    async def system(self, request):
        path=request.path
        if path.endswith('audit-logs'):
            with self.state.db() as db:
                rows=db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 200').fetchall()
            return web.json_response(self.list_response([dict(id=str(r['id']),timestamp=now_iso(r['created']),actor=safe(r['actor']),role='admin',action=r['action'],targetResource=r['target'],status=r['status'],ipAddress=r['ip']) for r in rows]))
        if path.endswith('diagnostics'):
            with self.state.bridge() as db:
                rows=db.execute("SELECT * FROM task_events ORDER BY id DESC LIMIT 100").fetchall()
            return web.json_response(self.list_response([dict(id=str(r['id']),timestamp=now_iso(r['created_at']),level='error' if r['kind'] in ('error','failed','blocked') else 'info',component='QQ 任务账本',message=safe(r['kind']+' '+r['detail'],1000),taskId=r['task_id']) for r in rows]))
        nodes=await self.nodes()
        return web.json_response(dict(version='1.1.0',commitHash=self.config.get('release','未记录'),buildTime=self.config.get('buildTime',''),nodeEnvironment='production',backup=self.config.get('backup',dict(lastBackupTime='',backupSizeBytes=0,autoBackupEnabled=False,destination='未取得备份记录')),integrations=dict(qqGateway='unknown',windowsBridge='unknown',remoteExecutors='connected' if all(n['status']=='healthy' for n in nodes) else 'disconnected'),permissions=dict(currentRole='admin',canEditModels=True,canDeleteKnowledge=True,canRestartServices=False)))

    async def behavior(self, request):
        cfg=self.bridge_config()
        return web.json_response(dict(id='production',name='现有 QQ 任务策略',promptVersion=self.config.get('release','production'),promptDiffSummary='从当前桥接配置读取；面板不修改提示词',systemPromptSnapshot='完整提示词包含运行时权限与会话上下文，此处不导出密钥和任务令牌。',maxTurnCount=0,timeoutSeconds=int(cfg.get('task_execution_timeout',1800)),toolExecutionPolicy='standard',notificationPolicy='action_and_finish_only',backendInvariants=dict(hardAuthorizationGuaranteed=True,messageDedupEnforced=True,completionCheckInvariant=True,protocolFilterApplied=True),updatedAt=now_iso(Path(self.config['bridgeConfig']).stat().st_mtime)))

    async def attachment(self, request):
        with self.state.bridge() as db:
            row=db.execute('SELECT * FROM attachments WHERE id=?',(request.match_info['id'],)).fetchone()
        if not row:
            raise ApiFailure(404,'ATTACHMENT_NOT_FOUND','附件不存在')
        src=decode(row['source_json'],{})
        raw=src.get('path') or src.get('file') or ''
        if not isinstance(raw,str):
            raw=''
        # Only local immutable stored media; never fetch arbitrary URLs with admin credentials.
        for container_path,host_path in self.config.get('attachmentRoots',{}).items():
            if raw.startswith(container_path.rstrip('/')+'/'):
                target=(Path(host_path)/raw[len(container_path.rstrip('/'))+1:]).resolve()
                if target.is_relative_to(Path(host_path).resolve()) and target.is_file():
                    response=web.FileResponse(target)
                    mime=row['mime_type'] or 'application/octet-stream'
                    response.content_type=mime if mime in ('image/png','image/jpeg','image/gif','image/webp') else 'application/octet-stream'
                    if not mime.startswith('image/'):
                        response.headers['Content-Disposition']="attachment"
                    return response
        raise ApiFailure(410,'ATTACHMENT_UNAVAILABLE','附件不在可访问的本地媒体目录；原始 QQ 附件可能已过期')

    def audit(self,request,action,target=''):
        self.state.audit(request['session']['actor'],action,target,ip=request['client_ip'])

    @staticmethod
    def list_response(items):
        return dict(items=items,nextCursor=None,observedAt=now_iso())


def create_app(config):
    panel=Panel(config)

    @web.middleware
    async def guard(request,handler):
        try:
            # Never trust forwarded headers from arbitrary clients. nginx is loopback only.
            request['client_ip']=request.headers.get('X-Real-IP',request.remote or '') if request.remote in ('127.0.0.1','::1') else request.remote or ''
            if request.method not in ('GET','HEAD'):
                if request.headers.get('Origin')!=config['origin']:
                    raise ApiFailure(403,'ORIGIN_REJECTED','请求来源不匹配')
            if request.path!=PREFIX+'/auth/login':
                session=panel.state.session(request.cookies.get(COOKIE))
                if not session:
                    raise ApiFailure(401,'AUTH_REQUIRED','请使用现有 AstrBot 管理员账号登录')
                request['session']=session
                if request.method not in ('GET','HEAD') and not hmac.compare_digest(request.headers.get('X-CSRF-Token',''),session['csrf']):
                    raise ApiFailure(403,'CSRF_REJECTED','会话校验失败，请刷新页面')
            response=await handler(request)
        except ApiFailure as e:
            response=web.json_response(dict(error=dict(code=e.code,message=e.message)),status=e.status)
        except (aiohttp.ClientError,asyncio.TimeoutError):
            response=web.json_response(dict(error=dict(code='UPSTREAM_UNAVAILABLE',message='上游接口暂不可用，请稍后重试')),status=503)
        except sqlite3.IntegrityError:
            response=web.json_response(dict(error=dict(code='RECORD_CONFLICT',message='同名记录已存在，请刷新')),status=409)
        except web.HTTPException as e:
            response=web.json_response(dict(error=dict(code='HTTP_'+str(e.status),message='接口不存在或请求格式无效')),status=e.status)
        except Exception as e:
            LOG.error('request failed: %s %s (%s)',request.method,request.path,type(e).__name__)
            response=web.json_response(dict(error=dict(code='INTERNAL_ERROR',message='接口处理失败，操作结果未确认')),status=500)
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'})
        return response

    app=web.Application(middlewares=[guard],client_max_size=128*1024)
    app['panel']=panel
    routes=[('POST','/auth/login',panel.login),('POST','/auth/logout',panel.logout),('GET','/bootstrap',panel.bootstrap),('GET','/overview',panel.overview),('GET','/tasks',panel.tasks),('GET','/tasks/{id}',panel.tasks),('POST','/tasks/{id}/actions',panel.task_action),('GET','/operations/{id}',panel.operation),('GET','/conversations',panel.conversations),('GET','/conversations/{id}',panel.conversations),('GET','/devices',panel.devices),('GET','/providers',panel.providers),('POST','/providers/discover',panel.discover),('POST','/providers',panel.providers),('PUT','/providers/{id}',panel.providers),('GET','/harnesses',panel.harnesses),('GET','/profiles',panel.profiles),('POST','/profiles/validate',panel.profiles),('PUT','/profiles/{id}',panel.profiles),('GET','/knowledge',panel.knowledge),('POST','/knowledge',panel.knowledge),('PUT','/knowledge/{id}',panel.knowledge),('DELETE','/knowledge/{id}',panel.knowledge),('GET','/system',panel.system),('GET','/system/diagnostics',panel.system),('GET','/system/audit-logs',panel.system),('GET','/behavior/policy',panel.behavior),('GET','/attachments/{id}',panel.attachment)]
    for method,path,handler in routes:
        app.router.add_route(method,PREFIX+path,handler)
    async def start(app):
        await panel.connections.start()
    async def close(app):
        await panel.connections.close()
    app.on_startup.append(start)
    app.on_cleanup.append(close)
    return app


if __name__=='__main__':
    config=json.loads(Path(os.environ.get('QQ_PANEL_CONFIG','/etc/qq-agent-admin/config.json')).read_text())
    web.run_app(create_app(config),host='127.0.0.1',port=int(config.get('port',6193)),access_log=None,print=None)
