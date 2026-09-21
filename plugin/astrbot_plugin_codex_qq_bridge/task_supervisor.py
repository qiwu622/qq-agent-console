"""A persistent 20-minute reporting clock, independent of model tool calls."""
from __future__ import annotations

import asyncio
import json

from .task_ledger import ACTIVE, TERMINAL, safe_text

STATUS_LABELS = {'queued':'排队中','running':'处理中','waiting':'等待处理','delegated':'子任务执行中',
                 'recovering':'正在恢复连接','completed':'已完成','failed':'失败','cancelled':'已取消','interrupted':'已中断'}


def format_task(task, now, *, detail=False):
    elapsed = max(0, int(((task.get('finished_at') or now) - task['created_at']) / 60))
    stale = max(0, int((now - task['activity_at']) / 60))
    lines = [f"任务 {task['id']} · {safe_text(task['title'],70)}",
             f"{STATUS_LABELS.get(task['status'],task['status'])}｜已用 {elapsed} 分钟｜{'电脑' if task['backend']=='desktop' else '服务器'}"]
    if task.get('parent_id'):
        lines.append(f"上级任务：{task['parent_id']}")
    if task.get('progress'):
        lines.append('当前：' + safe_text(task['progress'],170))
    if task['status'] in ACTIVE:
        lines.append(f"最近活动：{stale} 分钟前" + ('；尚无新的可核实进展。' if stale >= 20 else ''))
    if task.get('error'):
        lines.append('原因：' + safe_text(task['error'],170))
    if task['status'] in TERMINAL and task.get('result'):
        lines.append('结果：' + safe_text(task['result'],220 if detail else 130))
    artifacts = json.loads(task.get('artifacts') or '[]')
    if artifacts:
        lines.append(f"产物：{len(artifacts)} 个，发送“任务 {task['id']}”可查阅。")
    if task['status'] == 'waiting':
        lines.append('需要处理：请查看上述问题或发送“任务 '+task['id']+'”。')
    return '\n'.join(lines)


class TaskSupervisor:
    def __init__(self, ledger, send_text, read_state, *, interval=1200, poll_seconds=20):
        self.ledger = ledger
        self.send_text = send_text
        self.read_state = read_state
        self.interval = max(60, int(interval))
        self.poll_seconds = poll_seconds
        self.local_active = set()
        self._worker = None
        self.last_error = ''

    def start(self):
        if self._worker is None:
            self._worker = asyncio.create_task(self._loop(), name='qq-task-progress-20min')

    async def stop(self):
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    async def _loop(self):
        while True:
            try:
                await self.tick()
                self.last_error = ''
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = safe_text(exc)
            await asyncio.sleep(self.poll_seconds)

    async def tick(self):
        # Poll each external task separately so an offline PC cannot block other reports.
        for task in self.ledger.list(active=True, limit=200):
            if task['status'] == 'delegated':
                children = self.ledger.children(task['id'])
                if children and all(c['status'] in TERMINAL for c in children):
                    failed = [c for c in children if c['status'] != 'completed']
                    results = '\n'.join(f"{c['id']}: {c['result'] or c['error'] or c['status']}" for c in children)
                    self.ledger.finish(task['id'], 'failed' if failed else 'completed', result=results,
                                       error='有子任务未完成，请查看关联任务' if failed else '')
                continue
            if task['id'] in self.local_active:
                continue
            if not task['session_id']:
                if self.ledger.clock() - task['created_at'] > 120:
                    self.ledger.finish(task['id'], 'interrupted', error='服务重启前任务尚未提交，请继续此任务')
                continue
            try:
                state = await asyncio.wait_for(self.read_state(task), timeout=12)
            except Exception as exc:
                self.ledger.update(task['id'], progress='暂时无法读取执行端状态：'+safe_text(exc,150))
                continue
            if not state:
                continue
            next_status = state.get('status', 'running')
            if next_status in TERMINAL:
                self.ledger.finish(task['id'], next_status, result=state.get('result',''), error=state.get('error',''), artifacts=state.get('artifacts',[]))
            else:
                progress = state.get('progress') or task['progress']
                changed = progress != task['progress']
                changes = {'status':next_status, 'progress':progress}
                if next_status == 'waiting' and task['status'] != 'waiting':
                    changes['report_at'] = 0
                self.ledger.update(task['id'], activity=bool(state.get('new_activity') or changed), **changes)
                if changed:
                    self.ledger.event(task['id'], 'progress', progress)
        for task in self.ledger.report_candidates():
            # Short local replies are already delivered in the source window.
            # Child completion is reported once through its parent after aggregation.
            if task['status'] in TERMINAL and (task['parent_id'] or (
                task['status']=='completed' and not task['external'] and not self.ledger.children(task['id'])
                and (task['finished_at'] or 0)-task['created_at'] < self.interval)):
                self.ledger.report_sent(task['id'], terminal=True)
                continue
            claimed = self.ledger.claim_report(task['id'], self.interval)
            if not claimed:
                continue
            try:
                await self.send_text(claimed['notify_umo'], format_task(claimed,self.ledger.clock()))
            except Exception:
                self.ledger.release_report(task['id'])
                continue
            self.ledger.report_sent(task['id'], terminal=claimed['status'] in TERMINAL)


def hapi_snapshot(messages, detail, baseline):
    """Only user-visible messages and execution states; never reasoning text."""
    items = sorted((m for m in messages if int(m.get('seq',0)) > baseline), key=lambda m:int(m.get('seq',0)))
    progress, result, error, ready = '', '', '', False
    for item in items:
        content = item.get('content') or {}
        if content.get('role') not in ('agent','assistant'):
            continue
        inner = content.get('content') or {}
        if not isinstance(inner,dict):
            continue
        data = inner.get('data') or {}
        typ = data.get('type')
        if inner.get('type') == 'event':
            if typ == 'ready':
                ready = True
            elif typ == 'message' and str(data.get('message','')).startswith('Task failed:'):
                error = safe_text(data['message'])
        elif inner.get('type') == 'codex':
            if typ == 'message':
                text = str(data.get('message') or '')
                if '[[QQ_REPLY]]' in text:
                    result = text.split('[[QQ_REPLY]]',1)[1].split('[[/QQ_REPLY]]',1)[0].strip()
                else:
                    progress = safe_text(text,200)
                    result = text
            elif typ == 'tool-call':
                progress = '正在执行工具：' + safe_text(data.get('name',''),80)
            elif typ == 'tool-call-result':
                progress = '工具已返回，正在整理结果'
    if error:
        return {'status':'failed','error':error}
    if ready and result and not detail.get('thinking'):
        return {'status':'completed','result':result}
    if (detail.get('agentState') or {}).get('requests'):
        return {'status':'waiting','progress':'执行端正在等待问题回答或操作审批'}
    if not detail.get('active') and not detail.get('thinking'):
        return {'status':'interrupted','error':'执行会话已离线，未找到本轮完成结果'}
    return {'status':'running','progress':progress or '执行端运行中，尚未收到公开进度'}
