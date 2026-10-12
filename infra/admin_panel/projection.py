"""Translate the existing QQ ledger without inventing execution/delivery success."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .state import ApiFailure, now_iso


def safe(value, limit=20000):
    text = str(value or '')
    text = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', '[密钥已隐藏]', text)
    text = re.sub(r'(?i)(https?://)[^/\s@]+@', r'\1[认证已隐藏]@', text)
    text = re.sub(r'(?i)(bearer\s+|(?:api[_-]?key|access_token|refresh_token|token|password|authorization)[\s"\x27:=]+)[^\s"\x27,}]+', r'\1[已隐藏]', text)
    return text[:limit]


def decode(value, fallback):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return fallback


def version(row):
    return int(hashlib.sha256(json.dumps(dict(row), sort_keys=True, default=str).encode()).hexdigest()[:12], 16)


def confirmed_qq_receipt(raw):
    receipts = decode(raw, [])
    return isinstance(receipts, list) and bool(receipts) and all(
        isinstance(entry, dict) and type(entry.get('message_id')) in (int, str)
        and str(entry['message_id']).strip() and entry.get('retcode', 0) == 0
        and entry.get('status', 'ok') in ('ok', 'success') for entry in receipts)


def task_diagnostic(task, delivery):
    """Explain observed failures; never infer replay safety or expose raw bodies."""
    code = summary = action = None
    error = str(task.get('error') or '').lower()
    if task['status'] in ('blocked', 'failed', 'interrupted'):
        rules = [
            (('upstream_read_timeout', 'stream disconnected'), 'UPSTREAM_READ_TIMEOUT',
             '模型连接中断，未取得完整结束确认。', '先核对已有结果和工具记录，再决定是否继续；不要直接重做外部操作。'),
            (('upstream_connect_timeout', 'upstream_connection_error', 'connection refused'), 'UPSTREAM_CONNECTION_FAILED',
             '模型服务连接失败。', '检查当前服务商和网络；恢复后再核对任务状态。'),
            (('401', '403', 'unauthorized', 'account_unavailable'), 'AUTHENTICATION_FAILED',
             '模型服务认证或访问权限异常。', '检查服务商登录和凭据，不要在聊天中发送密钥。'),
            (('insufficient_quota', 'quota exceeded'), 'QUOTA_EXHAUSTED',
             '当前模型服务额度不足。', '检查服务商额度，或选择已验证的其他模型配置。'),
            (('429', 'too many requests'), 'RATE_LIMITED',
             '模型服务触发限流。', '等待限流恢复，先核对当前任务，避免反复提交。'),
            (('503', '502', '504', 'service unavailable'), 'UPSTREAM_UNAVAILABLE',
             '模型服务暂时不可用。', '检查服务商状态；已经执行过工具或发过答复时，先核对记录。'),
            (('produced no new output', '无有效进展', 'no new output'), 'EXECUTION_STALLED',
             '执行器长时间没有可确认的新输出。', '核对执行器状态和已有进度，保留原任务后再继续。'),
            (('执行上限', 'execution limit'), 'EXECUTION_DEADLINE',
             '本次执行达到时限，任务尚未完成。', '查看已保存进度，确认剩余目标后继续。'),
        ]
        for needles, candidate, explanation, guidance in rules:
            if any(value in error for value in needles):
                code, summary, action = candidate, explanation, guidance
                break
        if code is None:
            code, summary, action = 'EXECUTION_BLOCKED', '任务执行受阻，尚未确认完成。', '查看下方任务记录并核对执行器状态；不要盲目重放。'
    elif delivery == 'unknown' and task['status'] == 'completed':
        code, summary, action = 'DELIVERY_UNCONFIRMED', '执行已结束，QQ 送达尚未确认。', '先核对发送回执，不要重复发送。'
    elif delivery == 'failed':
        code, summary, action = 'DELIVERY_FAILED', '最终答复发送失败。', '检查 QQ 连接及发送回执，确认没有送达后再处理。'
    return dict(code=code, summary=summary, action=action) if code else None


def runtime_timing(task, observation, delivered_at):
    """Unknown measurements stay null; polling output is not the first token."""
    snapshot = decode(observation['snapshot'], {}) if observation else {}
    def delta(start, end):
        if not isinstance(start, (int,float)) or not isinstance(end, (int,float)) or end < start:
            return None
        return round((end-start)*1000)
    received = snapshot.get('receivedAt') or task['created_at']
    started = snapshot.get('executionStartedAt')
    accepted = snapshot.get('requestAcceptedAt')
    first = snapshot.get('firstOutputObservedAt')
    terminal = snapshot.get('terminalObservedAt')
    ended = snapshot.get('endedAt')
    phase = snapshot.get('phase', 'unknown')
    if task['status'] == 'completed' and delivered_at:
        phase = 'completed'
    elif task['status'] in ('failed','blocked','cancelled','interrupted'):
        phase = 'blocked'
    elif task['status'] == 'queued':
        phase = 'queued'
    return dict(source='runtime_observed' if observation else 'ledger',
        runId=observation['run_id'] if observation else None, sharedRun=bool(snapshot.get('sharedRun')),
        phase=phase, **{key:now_iso(value) if value else None for key,value in dict(
            receivedAt=received, executionStartedAt=started, requestAcceptedAt=accepted,
            firstOutputObservedAt=first, terminalObservedAt=terminal, replyDeliveredAt=delivered_at).items()},
        queueMs=delta(received,started), preparationMs=delta(started,accepted),
        timeToFirstOutputMs=delta(accepted,first), executionMs=delta(started,terminal or ended),
        deliveryMs=delta(terminal,delivered_at), totalMs=delta(received,delivered_at),
        runtimeSubmissionCount=snapshot.get('runtimeSubmissionCount'), toolCallCount=snapshot.get('toolCallCount'),
        retryAttempt=snapshot.get('retryAttempt'),
        nextRetryAt=now_iso(snapshot['nextRetryAt']) if phase == 'retrying' and snapshot.get('nextRetryAt') else None,
        modelCallCount=None, firstTokenMs=None,
        unknownReason='执行器未提供逐次模型调用或首 token 事件；首个输出时间来自轮询观察，非首 token 时间。' if observation else '历史任务未记录执行阶段，不能推算模型调用次数或首 token 时间。')


class LedgerProjection:
    def __init__(self, state):
        self.state = state

    def daily_tasks(self, timezone_name='Asia/Shanghai', at=None):
        """Count the whole ledger within a calendar day, independent of list limits."""
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
            raise ApiFailure(503, 'REPORTING_TIMEZONE_INVALID', '任务统计时区配置无效，请检查 reportingTimezone') from exc
        start = datetime.fromtimestamp(time.time() if at is None else at, zone).replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        with self.state.bridge() as db:
            total = db.execute('SELECT COUNT(*) FROM tracked_tasks WHERE created_at>=? AND created_at<?',
                               (start.timestamp(), end.timestamp())).fetchone()[0]
        return dict(total=total, timezone=timezone_name, date=start.date().isoformat())

    def tasks(self, query=None, task_id=None):
        query = query or {}
        with self.state.bridge() as db:
            has_observations = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_runtime_observations'").fetchone())
            sql = 'SELECT t.*,c.scope,c.peer_id FROM tracked_tasks t LEFT JOIN chats c ON c.umo=t.umo'
            rows = db.execute(sql + (' WHERE t.id=?' if task_id else ' ORDER BY t.updated_at DESC LIMIT 500'), (task_id,) if task_id else ()).fetchall()
            output = []
            for row in rows:
                r = dict(row)
                messages = [dict(x) for x in db.execute('SELECT m.* FROM messages m JOIN conversation_inbox i ON i.message_row_id=m.id WHERE i.task_id=? ORDER BY m.id', (r['id'],))]
                receipts = [dict(x) for x in db.execute('SELECT * FROM qq_reply_outbox WHERE task_id=? ORDER BY created_at', (r['id'],))]
                status = {'queued':'pending', 'cancelled':'stopped', 'interrupted':'blocked'}.get(r['status'], r['status'])
                finals = [x for x in receipts if x['kind'] in ('final', 'done')]
                delivery = 'unknown' if status == 'completed' else 'pending'
                if finals:
                    if all(x['state'] == 'sent' and confirmed_qq_receipt(x['receipt']) for x in finals):
                        delivery = 'delivered'
                    elif any(x['state'] in ('sending', 'unknown', 'sent') for x in finals):
                        delivery = 'unknown'
                    elif any(x['state'] == 'failed' for x in finals):
                        delivery = 'failed'
                    else:
                        delivery = 'pending'
                result = 'success' if status == 'completed' and r['result'] else 'failure' if status == 'failed' else 'partial' if r['result'] else 'none'
                observation = db.execute('SELECT * FROM task_runtime_observations WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1', (r['id'],)).fetchone() if has_observations else None
                profile = decode(observation['snapshot'], {}).get('executionProfile') if observation else None
                delivered = db.execute("SELECT MAX(created_at) FROM task_receipts WHERE task_id=? AND kind='qq_sent' AND detail='final'", (r['id'],)).fetchone()[0] if delivery == 'delivered' else None
                original = '\n\n'.join(safe(m['text']) for m in messages) or safe(r['title'])
                item = dict(id=r['id'], title=safe(r['title'],160), originalGoal=original,
                    ownerId=r['owner'], ownerName=next((m['sender_name'] for m in messages if m['sender_id']==r['owner']),r['owner']),
                    source='qq_group' if r['scope']=='group' else 'qq_private', sourceName=('QQ 群 ' if r['scope']=='group' else 'QQ 私聊 ') + str(r['peer_id'] or r['umo']),
                    sourceGroupId=r['peer_id'] if r['scope']=='group' else None,
                    executionStatus=status,resultStatus=result,deliveryStatus=delivery,
                    assignedHarness=r['backend'] if r['backend'] not in ('hapi','desktop') else 'codex',assignedModel='',
                    createdAt=now_iso(r['created_at']),updatedAt=now_iso(r['updated_at']),version=version(r),
                    activeTurnId=r['turn_id'] or None, messages=[],attachments=[],events=[],childTaskIds=[],outputArtifacts=[],allowedActions=[],
                    deliveryReceipt={'unknownReason':'账本尚无可确认的 QQ 送达回执'} if delivery=='unknown' else None)
                item['timing'] = runtime_timing(r, observation, delivered)
                item['diagnostic'] = task_diagnostic(r, delivery)
                if delivery == 'delivered':
                    ids = []
                    for receipt in finals:
                        decoded = decode(receipt['receipt'], [])
                        for entry in decoded if isinstance(decoded, list) else []:
                            if isinstance(entry, dict) and isinstance(entry.get('message_id'), (int,str)):
                                ids.append(safe(entry['message_id'], 120))
                    item['deliveryReceipt'] = dict(messageId=', '.join(dict.fromkeys(ids)) or None,
                                                   deliveredAt=now_iso(delivered) if delivered else None)
                item['executionProfile'] = profile
                if profile:
                    item['assignedModel'] = profile.get('modelId', '')
                    item['assignedHarness'] = profile.get('harnessId', item['assignedHarness'])
                item['messages'] = [dict(id=str(m['id']),taskId=r['id'],senderId=m['sender_id'],senderName=m['sender_name'],senderRole='user',content=safe(m['text']),timestamp=now_iso(m['sent_at']),rawMessageId=m['message_id']) for m in messages]
                if r['result']:
                    item['messages'].append(dict(id=r['id']+'-result',taskId=r['id'],senderId='executor',senderName='执行器',senderRole='assistant',content=safe(r['result']),timestamp=now_iso(r['updated_at'])))
                if r['error']:
                    item['messages'].append(dict(id=r['id']+'-error',taskId=r['id'],senderId='system',senderName='任务状态',senderRole='system',content=safe(r['error']),timestamp=now_iso(r['updated_at'])))
                for a in db.execute('SELECT DISTINCT a.* FROM attachments a JOIN conversation_inbox i ON i.message_row_id=a.message_row_id WHERE i.task_id=? ORDER BY a.created_at,a.id', (r['id'],)):
                    item['attachments'].append(dict(id=a['id'],name=a['name'],type='image' if a['kind']=='image' or str(a['mime_type']).startswith('image/') else 'file',url='/admin/api/v1/attachments/'+a['id'],sizeBytes=a['size'] or 0,mimeType=a['mime_type'] or 'application/octet-stream'))
                item['events'] = [dict(id=str(e['id']),timestamp=now_iso(e['created_at']),type='created' if e['kind']=='received' else 'tool_call',summary=safe(e['kind']+' '+e['detail'],500)) for e in db.execute('SELECT * FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 100',(r['id'],))]
                item['childTaskIds'] = [x[0] for x in db.execute('SELECT id FROM tracked_tasks WHERE parent_id=?',(r['id'],))]
                if r['backend']=='hapi' and r['session_id'] and status in ('running','waiting','blocked','recovering'):
                    item['allowedActions'] = ['reconcile']
                if all(not query.get(key) or query[key]=='all' or item[key]==query[key] for key in ('executionStatus','resultStatus','deliveryStatus')) and (not query.get('query') or query['query'].lower() in json.dumps(item,ensure_ascii=False).lower()):
                    output.append(item)
        if task_id:
            if not output:
                raise ApiFailure(404,'TASK_NOT_FOUND','任务不存在')
            return output[0]
        return output

    def task_record(self, task_id):
        with self.state.bridge() as db:
            row=db.execute('SELECT * FROM tracked_tasks WHERE id=?',(task_id,)).fetchone()
        if not row:
            raise ApiFailure(404,'TASK_NOT_FOUND','任务不存在')
        return dict(row)

    def conversations(self, selected=None):
        with self.state.bridge() as db:
            result=[]
            for chat in db.execute('SELECT * FROM chats ORDER BY updated_at DESC LIMIT 300'):
                cid=hashlib.sha256(chat['umo'].encode()).hexdigest()[:24]
                if selected and cid!=selected:
                    continue
                last=db.execute('SELECT * FROM messages WHERE umo=? ORDER BY id DESC LIMIT 1',(chat['umo'],)).fetchone()
                task=db.execute("SELECT id FROM tracked_tasks WHERE umo=? AND status IN ('running','queued','waiting','blocked','recovering') ORDER BY updated_at DESC LIMIT 1",(chat['umo'],)).fetchone()
                watch=db.execute("SELECT * FROM followup_watches WHERE umo=? AND state='active' AND expires_at>? ORDER BY expires_at DESC LIMIT 1",(chat['umo'],time.time())).fetchone()
                item=dict(id=cid,type='group' if chat['scope']=='group' else 'private',title=('群聊 ' if chat['scope']=='group' else '私聊 ')+chat['peer_id'],targetId=chat['peer_id'],lastSenderName=last['sender_name'] if last else '',lastMessageSnippet=safe(last['text'],120) if last else '',lastMessageTime=now_iso(last['sent_at'] if last else chat['updated_at']),unreadCount=0,activeTaskId=task['id'] if task else None,notificationSettings=dict(muteNotifications=False,pushUrgentOnly=True,bridgeBroadcast=False))
                if watch:
                    item['supplementWatch']=dict(active=True,originalSenderId=watch['sender_id'],originalSenderName=watch['sender_id'],expiresAt=now_iso(watch['expires_at']),remainingSeconds=max(0,int(watch['expires_at']-time.time())),messageCount=watch['received'],maxMessages=watch['max_messages'])
                if selected:
                    msgs=[dict(id=str(m['id']),conversationId=cid,senderId=m['sender_id'],senderName=m['sender_name'],isBot=False,isNotice=False,content=safe(m['text']),timestamp=now_iso(m['sent_at']),associatedTaskId=m['task_id']) for m in db.execute('SELECT m.*,i.task_id FROM messages m LEFT JOIN conversation_inbox i ON i.message_row_id=m.id WHERE m.umo=? ORDER BY m.id DESC LIMIT 100',(chat['umo'],))]
                    return {'conversation':item,'messages':list(reversed(msgs))}
                result.append(item)
        if selected:
            raise ApiFailure(404,'CONVERSATION_NOT_FOUND','会话不存在')
        return result

    def knowledge(self, query=None):
        query=query or {}
        with self.state.bridge() as db:
            rows=db.execute('SELECT * FROM knowledge_entries ORDER BY updated_at DESC LIMIT 500').fetchall()
        out=[]
        for r in rows:
            value=decode(r['value'],r['value'])
            panel=value.get('_panel',{}) if isinstance(value,dict) else {}
            content=value.get('content','') if panel else value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
            item=dict(id=r['id'],title=safe(r['title'],160),kind=panel.get('kind','snippet'),scope=panel.get('scope','group_specific'),source=panel.get('source','session_harvest'),version=r['version'],updatedAt=now_iso(r['updated_at']),owner=r['owner'],content=safe(content),tags=panel.get('tags',[]))
            if all(not query.get(k) or query[k]=='all' or query[k]==item[k] for k in ('scope','kind')) and (not query.get('query') or query['query'].lower() in (item['title']+item['content']).lower()):
                out.append(item)
        return out
