"""Local chat controls. Parsing is shared by intake and watch backfill."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .task_ledger import ACTIVE, safe_text
from .runtime_profiles import read_profile

LABELS = {
    'queued': '待执行', 'running': '执行中', 'waiting': '等待补充',
    'blocked': '受阻', 'completed': '已完成', 'failed': '失败',
    'cancelled': '已取消', 'interrupted': '已中断',
    'delegated': '子任务执行中', 'recovering': '正在核对连接',
}


def parse_chat_command(text):
    value = (text or '').strip().strip('。？！?!').strip()
    quoted=re.match(r'^\s*\[引用消息\(.*?MSG_ID:\s*([^\]]+)\)\]\s*',value,re.S)
    cancel_body=value[quoted.end():].strip() if quoted else value
    cancel=re.fullmatch(r'(?:取消(?:当前)?任务|停止(?:当前)?任务|取消吧?|停下|停止|/bot cancel)(?:\s+([a-f0-9]{12}))?',cancel_body,re.I)
    if cancel:
        return {'action':'cancel','id':cancel.group(1).lower() if cancel.group(1) else None,
                'reply_id':quoted.group(1).strip() if quoted else None}
    aliases = {
        '机器人帮助': 'help', '使用帮助': 'help', '机器人状态': 'status',
        '任务面板': 'panel', '任务列表': 'tasks', '当前任务': 'tasks',
        '任务进度': 'tasks', '我的任务': 'mine', '最近任务': 'recent',
        '当前模型': 'model', '你是什么模型': 'model', '你是哪个模型': 'model', '现在用的什么模型': 'model',
        '/codex': 'status', 'codex': 'status',
        '/codex status': 'status', 'codex status': 'status',
        '/codex 状态': 'status', 'codex 状态': 'status',
        '/codex help': 'help', 'codex help': 'help', '/codex 帮助': 'help',
        '/bot': 'help', '/bot help': 'help', '/bot status': 'status',
        '/bot tasks': 'tasks', '/bot mine': 'mine', '/bot recent': 'recent',
        '/bot model': 'model',
        '课表状态': 'timetable_status', '/bot timetable': 'timetable_status',
        '桌面监控状态': 'desktop_watch_status', '/bot watch-status': 'desktop_watch_status',
        '停止桌面监控': 'desktop_watch_stop', '/bot watch-stop': 'desktop_watch_stop',
    }
    action = aliases.get(value.lower())
    if action:
        return {'action': action}
    detail = re.fullmatch(r'(?:任务详情|任务进度|/bot task)\s+([a-f0-9]{12})', value, re.I)
    if detail:
        return {'action': 'detail', 'id': detail.group(1).lower()}
    page = re.fullmatch(r'(任务列表|当前任务|任务进度|我的任务|最近任务|/bot tasks|/bot mine|/bot recent)\s+(-?[0-9]+)', value, re.I)
    if page:
        number = page.group(2)
        if len(number) > 6 or not number.isdigit() or int(number) < 1:
            return {'action': 'help', 'pageError': True}
        return {'action': aliases[page.group(1).lower()], 'page': int(number)}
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
    cancelling=row['status']!='cancelled' and db.execute("SELECT 1 FROM task_receipts WHERE task_id=? AND kind='cancel_requested'",(row['id'],)).fetchone()
    label='取消待确认' if cancelling else LABELS.get(row['status'], '状态待核对')
    lines = [f"{row['id']} · {label} · {safe_text(row['title'], 80)}"]
    if row['conversation_archived_at']:
        lines.append('已转入历史记录；未自动重试或标为完成。')
    lines.append('记录更新：' + _age(row['updated_at'], now))
    if row['progress'] and not (row['status']=='completed' and row['progress']=='结果已送达，等待执行轮次终止确认'):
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


def _model_status(state, admin, mode):
    if admin and mode == 'pc_admin':
        return '当前为电脑项目模式。这个入口尚无可核实的桌面模型配置，请查看桌面会话或对应任务的执行记录。'
    scope = 'admin' if admin else 'public'
    label = '管理员执行范围' if admin else '公共执行范围'
    try:
        profile = read_profile(state.path, 'server' if admin else 'normal')
    except Exception:
        return label + '的模型配置暂不可读，请在管理面板核对。'
    if not profile:
        return label + '尚无可核实的模型配置记录，请查看管理面板的“模型与行为”。'
    version = profile.get('version')
    version_label = str(version) if type(version) is int and version > 0 else '未知'
    fields = lambda value: ('模型：' + safe_text(value.get('modelId'), 120)
                           + '\n执行器：' + safe_text(value.get('harnessId'), 60)
                           + '\n服务商：' + safe_text(value.get('providerId'), 80))
    lines = [label + f' · 新轮次配置 v{version_label}', fields(profile),
             '思考档位：' + safe_text(profile.get('reasoningEffort') or '未记录', 30)]
    path = Path(state.path).parent / 'admin-panel' / ('applied-' + scope + '.json')
    try:
        ack = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        if ack is not None and not isinstance(ack, dict):
            raise ValueError('invalid acknowledgement')
    except Exception:
        lines.append('最近一次执行确认暂不可读，不能确认当前配置已被执行端采用。')
        return '\n'.join(lines)
    if not ack:
        lines.append('尚无执行端确认记录；下次实际执行后才能确认生效。')
    else:
        acknowledged = ack.get('profileVersion')
        acknowledged_label = str(acknowledged) if type(acknowledged) is int and acknowledged > 0 else '未知'
        lines.append(f'最近一次执行端确认 v{acknowledged_label}：\n' + fields(ack))
        when = ack.get('appliedAt')
        if type(when) in (int, float) and 0 < when <= state.clock() + 60:
            lines.append('确认时间：' + _age(when, state.clock()))
        matches = type(version) is int and version > 0 and type(acknowledged) is int and acknowledged == version and all(
            profile.get(key) == ack.get(key) for key in ('modelId', 'harnessId', 'providerId'))
        lines.append('最近确认与当前配置一致。' if matches else '当前配置尚无匹配的执行确认。')
        lines.append('这是该执行范围最近一次的记录，不表示当前聊天有任务正在运行。')
    return '\n'.join(lines)


def render_chat_command(state, command, *, umo, sender, admin=False, mode='normal', dashboard_url=''):
    action = command['action']
    if action == 'model':
        return _model_status(state, admin, mode)
    if action == 'help':
        if command.get('pageError'):
            return '页码应从 1 开始，例如“我的任务 2”或“最近任务 2”。'
        return ('未识别此 /bot 指令。\n' if command.get('invalid') else '') + (
            '机器人使用帮助\n'
            '直接描述目标即可；群里请先 @我。\n'
            '• 我的任务：查看自己在当前窗口的未完成任务\n'
            '• 当前任务：查看未完成任务；最近任务：查看最近记录\n'
            '• 任务详情 编号：查看进展、结果和 QQ 送达确认\n'
            '• 取消当前任务 / 取消任务 编号：取消自己在本窗口的工作；已在执行的操作需等结束核对\n'
            '• 机器人状态：快速查询；任务面板：打开只读任务页（如已配置）\n'
            '• 当前模型：查看新轮次配置及最近一次执行端确认\n'
            '• 我的任务 2 / 最近任务 2：查看第二页\n'
            '• 桌面监控状态 / 停止桌面监控：管理持续监控（管理员私聊）\n'
            '• 课表状态：查询今天是否发送及回执（管理员私聊）\n'
            '• 继续任务 编号：补充自己的未完成任务；新任务：另开目标\n'
            '补图时可引用原消息并 @我；已开启补充监听时可直接发送。\n'
            '也支持 /bot help、status、model、tasks、mine、recent、task 编号。'
        )

    scope = None if admin and action != 'mine' else umo
    if hasattr(state,'archive_stale_conversations'):
        state.archive_stale_conversations(scope,sender if action=='mine' else None)
    label = '我的任务（当前窗口）' if action == 'mine' else ('管理员全局任务' if scope is None else '当前窗口任务')
    clauses, args = ([] if action == 'detail' else ["record_kind='task'"]), []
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
        active_where=where+(' AND ' if where else ' WHERE ')+"conversation_archived_at=0 AND status IN ('queued','running','waiting','blocked','delegated','recovering')"
        active_counts={r['status']:r['n'] for r in db.execute('SELECT status,count(*) n FROM tracked_tasks'+active_where+' GROUP BY status',args)}
        active=sum(active_counts.values())
        if action == 'recent':
            selected_where = where
            order = 'updated_at DESC,id DESC'
        else:
            selected_where = active_where
            order = "CASE status WHEN 'running' THEN 0 WHEN 'delegated' THEN 1 WHEN 'recovering' THEN 2 WHEN 'queued' THEN 3 WHEN 'waiting' THEN 4 ELSE 5 END,updated_at DESC,id DESC"
        limit = 3 if action == 'status' else 6
        matching = total if action == 'recent' else active
        pages = max(1, (matching + limit - 1) // limit)
        page = command.get('page', 1)
        next_command = {'mine': '我的任务', 'recent': '最近任务'}.get(action, '当前任务')
        if page > pages:
            return f'{label}目前共 {matching} 项、{pages} 页。请发送“{next_command} 1”重新查询。'
        offset = (page - 1) * limit
        rows = db.execute('SELECT * FROM tracked_tasks' + selected_where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', (*args, limit, offset)).fetchall()
        lines = [label + f' · 未完成 {active} 项 · 总计 {total} 项']
        if action == 'status':
            lines.insert(0, '机器人状态 · ' + {'server': '服务器模式', 'normal': '隔离模式', 'pc_admin': '电脑项目模式'}.get(mode, '模式待核对'))
        if active:
            lines.append(' / '.join(f'{LABELS[key]} {active_counts[key]}' for key in ACTIVE if active_counts.get(key)))
        if rows:
            lines.extend(_task_lines(db, row, now) for row in rows)
            if matching > limit and action == 'status':
                lines.append('发送“当前任务”查看完整未完成列表。')
            elif pages > 1:
                navigation = [f'第 {page}/{pages} 页，显示第 {offset+1}–{offset+len(rows)} 项。']
                if page > 1:
                    navigation.append(f'上一页：{next_command} {page-1}')
                if page < pages:
                    navigation.append(f'下一页：{next_command} {page+1}')
                lines.append('\n'.join(navigation))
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
