"""Coordinate task ownership, execution adapters, and background reporting."""
from __future__ import annotations
import asyncio
import json
import re

from .task_ledger import TaskLedger, ACTIVE, TERMINAL, safe_text
from .task_supervisor import TaskSupervisor, hapi_snapshot, format_task
from .task_tools import TaskTools
from .event_routing import resolve_group_id


class TaskController:
    def __init__(self, config, store, runtime, desktop, send_text, events):
        self.config, self.store, self.runtime, self.desktop = config, store, runtime, desktop
        self.send_text = send_text
        self.ledger = TaskLedger(store.path)
        self.current = {}
        self.tokens = {}
        self.supervisor = TaskSupervisor(self.ledger, send_text, self.read_state,
            interval=int(config.get('admin_progress_interval',1200)))
        self.tools = TaskTools(self.ledger, events, self.current.get, self.is_admin)

    def is_admin(self, event):
        return bool(event and not resolve_group_id(event) and str(event.get_sender_id()) == str(self.config.get('server_admin_qq','3498083910')))

    def begin(self, event, mode, text, *, related_id=None):
        umo = str(event.unified_msg_origin)
        platform = umo.split(':',1)[0]
        admin_umo = platform + ':FriendMessage:' + str(self.config.get('server_admin_qq','3498083910'))
        return self.ledger.create(umo=umo,owner=str(event.get_sender_id()), title=text,mode=mode, related_id=related_id, notify_umo=admin_umo)

    def activate(self, task_id, umo, token):
        self.current[umo] = task_id
        self.tokens[task_id] = token
        self.supervisor.local_active.add(task_id)
        self.ledger.update(task_id,status='running',progress='正在连接执行端',activity=True)

    def deactivate(self, task_id, umo):
        self.supervisor.local_active.discard(task_id)
        self.tokens.pop(task_id,None)
        if self.current.get(umo) == task_id:
            self.current.pop(umo,None)

    async def activity(self, umo, state):
        task_id = self.current.get(umo)
        if not task_id:
            return
        changes = {k:v for k,v in state.items() if k in ('session_id','workspace','baseline','progress')}
        previous = self.ledger.get(task_id)
        if changes:
            self.ledger.update(task_id,activity=state.get('activity',False),**changes)
        if state.get('progress') and state['progress'] != previous['progress']:
            self.ledger.event(task_id,'progress',state['progress'])
        token = self.tokens.get(task_id)
        if token:
            self.store.renew_context_token(token,600)

    async def read_state(self, task):
        if task['backend']=='desktop':
            data = await self.desktop.task_status(task['session_id'],task['turn_id'])
            state = data.get('task') or {}
            approvals = data.get('approvals') or []
            if approvals:
                return {'status':'waiting','progress':'桌面任务需要审批。请发送“批准任务 '+task['id']+'”或“拒绝任务 '+task['id']+'”。'}
            return state or {'status':'recovering','progress':'尚未找到该轮次的状态，等待执行端同步'}
        from astrbot_plugin_hapi_connector import session_ops
        client = self.runtime.client_for_mode(task['mode'])
        detail = await session_ops.fetch_session_detail(client,task['session_id'])
        messages = await session_ops.fetch_messages(client,task['session_id'],limit=100)
        return hapi_snapshot(messages,detail,task['baseline'])

    async def track_handoff(self, umo, name, arguments, response):
        parent_id = self.current.get(umo)
        if not parent_id:
            return
        parent = self.ledger.get(parent_id)
        if name in ('desktop_codex_send_message','desktop_codex_create_thread'):
            data = json.loads(response.get('text') or '{}')
            thread,turn = data.get('thread') or {},data.get('turn') or {}
            if not data.get('queued') or not thread.get('id') or not turn.get('id'):
                return
            prior = next((t for t in self.ledger.list(umo,limit=100) if t['session_id']==thread['id'] and t['turn_id']==turn['id']),None)
            if prior:
                return
            child = self.ledger.create(umo=umo, owner=parent['owner'],title=arguments.get('message') or thread.get('name') or '桌面任务',
                mode='pc_admin',backend='desktop',parent_id=parent_id,external=True,session_id=thread['id'],turn_id=turn['id'],
                workspace=thread.get('cwd',''),notify_umo=parent['notify_umo'])
            self.ledger.event(parent_id,'handoff','已交给桌面子任务 '+child['id'])
            response['task_id'] = child['id']
            response['text'] += '\n已登记子任务 '+child['id']+'；后台持续跟踪，并每 20 分钟汇报。提交不代表完成。'
        elif name in ('hapi_coding_send_message','hapi_coding_create_session'):
            # HAPI tool text is formatted by the connector; only accept exact IDs returned by it.
            text = response.get('text','')
            match = re.search(r'(?:session_id|sessionId|会话\s*ID)[\s\"\':：=]+([a-f0-9-]{36})',text,re.I)
            sid = str(arguments.get('session_id') or (match.group(1) if match else ''))
            if not re.fullmatch(r'[a-f0-9-]{36}',sid) or not parent['mode']=='server':
                return
            from astrbot_plugin_hapi_connector import session_ops
            client=self.runtime.client_for_mode('server')
            messages=await session_ops.fetch_messages(client,sid,limit=15)
            last_user=max((int(m.get('seq',0)) for m in messages if (m.get('content') or {}).get('role')=='user'),default=0)
            if not last_user:
                return
            child=self.ledger.create(umo=umo,owner=parent['owner'],title=arguments.get('message') or '服务器子任务',mode='server',
                parent_id=parent_id,external=True,session_id=sid,notify_umo=parent['notify_umo'])
            self.ledger.update(child['id'],baseline=last_user)
            response['text'] += '\n关联任务编号：'+child['id']

    async def command(self, event, text):
        """Handle observability before the per-window execution lock."""
        umo=str(event.unified_msg_origin)
        scope=None if self.is_admin(event) else umo
        value=text.strip().strip('？?。！!')
        if value in {'任务面板','任务列表','所有任务','进度','状态','当前任务','任务进度','运行状态'}:
            return self.tools.overview(scope)
        if value in {'查看记忆','记忆列表','资料列表','你记住了什么'}:
            entries=self.ledger.knowledge(umo,limit=30)
            return '\n'.join(f"{x['id']} · {x['title']}（v{x['version']}）\n{safe_text(json.dumps(x['value'],ensure_ascii=False),180)}" for x in entries) or '当前窗口尚无结构化记忆。可以说“记住：……”来保存。'
        match=re.fullmatch(r'(?:任务|查看任务|那个任务)\s+([a-f0-9]{12})',value)
        if match:
            task=self.ledger.get(match.group(1),scope)
            if not task:
                return '找不到可访问的任务。'
            detail=format_task(task,self.ledger.clock(),detail=True)
            children=self.ledger.children(task['id'])
            if children:
                detail+='\n关联子任务：'+ '、'.join(c['id']+' '+c['status'] for c in children)
            return detail
        match=re.fullmatch(r'(批准任务|拒绝任务)\s+([a-f0-9]{12})',value)
        if match and self.is_admin(event):
            task=self.ledger.get(match.group(2),umo)
            if not task or task['backend']!='desktop':
                return '找不到本私聊关联的桌面任务。'
            approvals=await self.desktop.list_pending_approvals(task['session_id'])
            if len(approvals)!=1:
                return '当前审批不是唯一一项，请在桌面逐项处理。'
            decision='accept' if match.group(1)=='批准任务' else 'decline'
            await self.desktop.respond_approval(approvals[0]['approval_id'],decision)
            self.ledger.update(task['id'],status='running',progress='管理员已处理审批',activity=True)
            return '已处理该任务审批。'
        return None

    def continuation(self, event, text):
        match=re.fullmatch(r'继续任务\s+([a-f0-9]{12})(?:\s+(.*))?',text.strip(),re.S)
        if not match:
            return text,None
        task=self.ledger.get(match.group(1),str(event.unified_msg_origin))
        if not task:
            raise ValueError('只能在任务原窗口继续，请先查询任务编号')
        if task['status'] in ACTIVE:
            raise ValueError('该任务仍在执行，可先查询进度')
        prompt=(f"继续任务 {task['id']}：{task['title']}。此前结果：{task['result']}。"
                f"产物记录：{task['artifacts']}。本次要求：{match.group(2) or '继续完成未完成部分'}。")
        if task['backend']=='desktop':
            prompt+=f"原桌面任务ID：{task['session_id']}，使用 desktop_codex_send_message 继续该任务。"
        return prompt,task['id']
