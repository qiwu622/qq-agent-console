"""Local, read-only chat controls. Parsing is shared by intake and watch backfill."""
from __future__ import annotations

import json
import re

from .task_ledger import ACTIVE, safe_text

LABELS = {
    'queued': '待执行', 'running': '执行中', 'waiting': '等待补充',
    'blocked': '受阻', 'completed': '已完成', 'failed': '失败',
    'cancelled': '已取消', 'interrupted': '已中断',
    'delegated': '子任务执行中', 'recovering': '正在核对连接',
}


def parse_chat_command(text):
    value = (text or '').strip().strip('。？！?!').strip()
    aliases = {
        '机器人帮助': 'help', '使用帮助': 'help', '机器人状态': 'status',
        '任务面板': 'panel', '任务列表': 'tasks', '当前任务': 'tasks',
        '任务进度': 'tasks', '我的任务': 'mine', '最近任务': 'recent',
        '/codex': 'status', 'codex': 'status',
        '/codex status': 'status', 'codex status': 'status',
        '/codex 状态': 'status', 'codex 状态': 'status',
        '/codex help': 'help', 'codex help': 'help', '/codex 帮助': 'help',
        '/bot': 'help', '/bot help': 'help', '/bot status': 'status',
        '/bot tasks': 'tasks', '/bot mine': 'mine', '/bot recent': 'recent',
    }
    action = aliases.get(value.lower())
    if action:
        return {'action': action}
    detail = re.fullmatch(r'(?:任务详情|任务进度|/bot task)\s+([a-f0-9]{12})', value, re.I)
    if detail:
        return {'action': 'detail', 'id': detail.group(1).lower()}
    # A mistyped control must not silently become a model task.
    if re.match(r'^/bot(?:\s|$)', value, re.I):
        return {'action': 'help', 'invalid': True}
    return None


def _age(value, now):
    seconds = max(0, int(now - value))
    if seconds < 60:
        return '刚刚'
    if seconds < 3600:
        return f'{seconds // 60} 分钟前'
    if seconds < 86400:
        return f'{seconds // 3600} 小时前'
    return f'{seconds // 86400} 天前'


def _delivery(db, task_id):
    final = db.execute("SELECT state,receipt FROM qq_reply_outbox WHERE task_id=? AND kind='final' ORDER BY created_at DESC,reply_id DESC LIMIT 1", (task_id,)).fetchone()
    if not final:
        return '最终答复：尚无送达确认'
    try:
        receipt = json.loads(final['receipt'])
    except (ValueError, TypeError):
        receipt = None
    confirmed = isinstance(receipt, list) and bool(receipt) and all(
        isinstance(item, dict) and item.get('transport') == 'onebot'
        and type(item.get('message_id')) in (int, str) and str(item['message_id']).strip()
        and item.get('retcode', 0) == 0 and item.get('status', 'ok') in ('ok', 'success')
        for item in receipt
    )
    if final['state'] == 'sent' and confirmed:
        return '最终答复：QQ 已确认送达'
    return '最终答复：送达结果待核对，不自动重发'


def _task_lines(db, row, now, detail=False):
    lines = [f"{row['id']} · {LABELS.get(row['status'], '状态待核对')} · {safe_text(row['title'], 80)}"]
    lines.append('记录更新：' + _age(row['updated_at'], now))
    if row['progress']:
        lines.append('进展：' + safe_text(row['progress'], 200 if detail else 100))
    if row['error']:
        lines.append('原因：' + safe_text(row['error'], 300 if detail else 140))
    if detail or row['status'] == 'completed':
        lines.append(_delivery(db, row['id']))
    if detail and row['result']:
        lines.append('结果摘要：' + safe_text(row['result'], 600))
    watch = db.execute("SELECT expires_at,max_messages,received FROM followup_watches WHERE task_id=? AND state='active' AND expires_at>?", (row['id'], now)).fetchone()
    if watch:
        lines.append(f"补充监听：还可接收 {max(0, watch['max_messages'] - watch['received'])} 条，{max(1, int(watch['expires_at'] - now))} 秒后结束")
    return '\n'.join(lines)


def render_chat_command(state, command, *, umo, sender, admin=False, mode='normal', dashboard_url=''):
    action = command['action']
    if action == 'help':
        return ('未识别此 /bot 指令。\n' if command.get('invalid') else '') + (
            '机器人使用帮助\n'
            '直接描述目标即可；群里请先 @我。\n'
            '• 我的任务：查看自己在当前窗口的未完成任务\n'
            '• 当前任务：查看未完成任务；最近任务：查看最近记录\n'
            '• 任务详情 编号：查看进展、结果和 QQ 送达确认\n'
            '• 机器人状态：快速查询；任务面板：打开只读任务页（如已配置）\n'
            '• 继续任务 编号：补充自己的未完成任务；新任务：另开目标\n'
            '补图时可引用原消息并 @我；已开启补充监听时可直接发送。\n'
            '也支持 /bot help、status、tasks、mine、recent、task 编号。'
        )

    scope = None if admin and action != 'mine' else umo
    label = '我的任务（当前窗口）' if action == 'mine' else ('管理员全局任务' if scope is None else '当前窗口任务')
    clauses, args = [], []
    if scope:
        clauses.append('umo=?'); args.append(scope)
    if action == 'mine':
        clauses.append('owner=?'); args.append(sender)
    if action == 'detail':
        clauses.append('id=?'); args.append(command['id'])
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    now = state.clock()
    with state.db() as db:
        db.execute('BEGIN')  # Counts and displayed rows share one read snapshot.
        if action == 'detail':
            row = db.execute('SELECT * FROM tracked_tasks' + where, args).fetchone()
            return _task_lines(db, row, now, detail=True) if row else '在可访问的窗口中没有找到该任务，请核对完整任务编号。'
        counts = {r['status']: r['n'] for r in db.execute('SELECT status,count(*) n FROM tracked_tasks' + where + ' GROUP BY status', args)}
        total = sum(counts.values())
        active = sum(counts.get(key, 0) for key in ACTIVE)
        if action == 'recent':
            selected_where = where
            order = 'updated_at DESC,id DESC'
        else:
            selected_where = where + (' AND ' if where else ' WHERE ') + "status IN ('queued','running','waiting','blocked','delegated','recovering')"
            order = "CASE status WHEN 'running' THEN 0 WHEN 'delegated' THEN 1 WHEN 'recovering' THEN 2 WHEN 'queued' THEN 3 WHEN 'waiting' THEN 4 ELSE 5 END,updated_at DESC,id DESC"
        limit = 3 if action == 'status' else 6
        rows = db.execute('SELECT * FROM tracked_tasks' + selected_where + ' ORDER BY ' + order + ' LIMIT ?', (*args, limit)).fetchall()
        lines = [label + f' · 未完成 {active} 项 · 总计 {total} 项']
        if action == 'status':
            lines.insert(0, '机器人状态 · ' + {'server': '服务器模式', 'normal': '隔离模式', 'pc_admin': '电脑项目模式'}.get(mode, '模式待核对'))
        if active:
            lines.append(' / '.join(f'{LABELS[key]} {counts[key]}' for key in ACTIVE if counts.get(key)))
        if rows:
            lines.extend(_task_lines(db, row, now) for row in rows)
            matching = total if action == 'recent' else active
            if matching > len(rows):
                lines.append(f'已显示 {len(rows)}/{matching} 项，可用“我的任务”缩小范围，或“任务详情 编号”查询。')
        else:
            lines.append('当前没有未完成任务。发送“最近任务”查看历史。' if total else '当前没有已登记任务，直接发送目标即可。')
        if rows:
            lines.append('发送“任务详情 编号”查看结果与送达确认。')
    if action == 'panel':
        if dashboard_url:
            lines.append('任务页（只读，15 分钟有效）：' + dashboard_url + '#' + state.issue_view(scope))
        else:
            lines.append('尚未配置独立任务页，可直接使用上述查询指令。')
    return '\n\n'.join(lines)
