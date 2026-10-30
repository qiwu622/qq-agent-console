"""Durable ingress, task membership, bounded follow-up watches and delivery receipts.

The live inbox is a view of these records, never the source of completion truth.
No method here automatically replays a tool or an uncertain delivery.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid

from .task_ledger import TaskLedger, safe_text
from .chat_commands import LABELS, parse_chat_command

FOLLOWUP = re.compile(r'^(?:请继续|继续|接着|补充|还有|另外补|上面|这几张|这些|查看上面|请查看上面|答案|不用解析|更正|改成|(?:对(?:的)?|是的)(?=$|[\s，,。.!！?？:：]))')
NEW_TASK = re.compile(r'^(?:新任务|换个话题|换个任务|另一个任务|另开(?:一个)?任务|重新开始)')
CORRECTION = re.compile(r'^(?:先别|不要|不用|别|改成|更正|补充|刚才|那个|还是|我说的是|第[一二三四五六七八九十\d]+[张个份])')
WORK_REQUEST = re.compile(r'检查|查看|排查|分析|整理|处理|答题|修复|部署|重启|关机|安装|上传|下载|生成|创建|修改|监控|提醒|定时|帮我查|搜索|查一下|任务|文件|图片|发图|写(?:一|个|份|代码)|发(?:送|给)|删除|取消|停止')
BARE_CONTINUE = re.compile(r'^(?:请)?(?:继续(?:吧|执行|处理|做)?|接着(?:做|处理|执行)?)[\s。.!！?？]*$')


def message_body(text):
    """Strip only AstrBot's leading quote wrapper; keep the original in storage."""
    return re.sub(r'^\s*\[引用消息\(.*?MSG_ID:\s*[^\]]+\)\]\s*', '', text, count=1, flags=re.S).strip()


def conversation_intent(text):
    body = message_body(text).strip(' 。！!？?～~')
    return 'chat' if re.fullmatch(r'(?:好?无聊(?:啊|呀|了)?|唉+|哎+|哈哈+|你好(?:啊|呀)?|嗨|哈喽|早(?:上好)?|晚安|累了|好累|陪我聊(?:聊|会儿|一会)?|聊聊天|你在干嘛|你真的是笨蛋ai[唉啊呀]?)', body, re.I) else 'request'


def message_reply_scope(text):
    """An aside can be answered without declaring the shared work complete."""
    body = re.sub(r'[\s，,。.!！?？]', '', message_body(text))
    checkin = re.fullmatch(r'(?:测到哪了|做到哪了|进展怎么样|进度怎么样|现在进度|怎么样了|好了没|好了吗|完成了吗|'
                          r'知道了吗|明白了吗|收到没|收到没有|在吗|人呢|回复我|先回复我|先回我|'
                          r'人呢先回复我|人呢先回我)', body)
    aside_question = not WORK_REQUEST.search(body) and re.search(r'为什么.*慢|怎么.*(?:慢|不回|没回)|多久.*(?:好|完成)|还要多久', body)
    return 'message' if checkin or aside_question or conversation_intent(text) == 'chat' else 'task'


def continuation_choices(candidates):
    titles = [re.sub(r'\s+', ' ', safe_text(message_body(t.get('origin_text') or t['title']), 32)) for t in candidates[:2]]
    return '你想接着聊“'+'”还是“'.join(titles)+'”？引用要继续的那条消息就行。'


class ConversationState(TaskLedger):
    message_body = staticmethod(message_body)
    conversation_intent = staticmethod(conversation_intent)
    message_reply_scope = staticmethod(message_reply_scope)

    def resolve_reply_task(self, umo, sender, reply_id):
        """Resolve own original messages or confirmed bot replies, never another owner."""
        with self.db() as db:
            original = db.execute(
                'SELECT i.task_id FROM messages m JOIN conversation_inbox i ON i.message_row_id=m.id '
                'JOIN tracked_tasks t ON t.id=i.task_id WHERE m.umo=? AND m.sender_id=? AND m.message_id=? '
                "AND t.status IN ('queued','running','waiting','blocked','recovering','completed')",
                (umo,sender,str(reply_id))).fetchone()
            if original:
                return original['task_id']
            rows = db.execute(
                'SELECT o.task_id,o.receipt FROM qq_reply_outbox o JOIN tracked_tasks t ON t.id=o.task_id '
                "WHERE o.umo=? AND t.owner=? AND o.state='sent' "
                "AND t.status IN ('queued','running','waiting','blocked','recovering','completed') ORDER BY o.created_at DESC",
                (umo,sender)).fetchall()
        for row in rows:
            try:
                receipts = json.loads(row['receipt'])
                if isinstance(receipts,dict):receipts=[receipts]
                if any(isinstance(r,dict) and str(r.get('message_id',r.get('id',''))) == str(reply_id) for r in receipts):
                    return row['task_id']
            except (ValueError,TypeError):
                pass
        return None

    def __init__(self, path, clock=time.time):
        super().__init__(path, clock)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS conversation_inbox (
              message_row_id INTEGER PRIMARY KEY, umo TEXT NOT NULL, sender_id TEXT NOT NULL,
              task_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued', read_at REAL,
              created_at REAL NOT NULL, error TEXT NOT NULL DEFAULT '');
            CREATE INDEX IF NOT EXISTS conversation_inbox_scope ON conversation_inbox(umo,state,message_row_id);
            CREATE TABLE IF NOT EXISTS conversation_followup_exclusions (
              message_row_id INTEGER PRIMARY KEY, reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS followup_watches (
              id TEXT PRIMARY KEY, umo TEXT NOT NULL, sender_id TEXT NOT NULL, task_id TEXT NOT NULL,
              origin_row INTEGER NOT NULL, expires_at REAL NOT NULL, max_messages INTEGER NOT NULL,
              received INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active',
              UNIQUE(umo,task_id));
            CREATE TABLE IF NOT EXISTS followup_consumed (
              watch_id TEXT NOT NULL, message_row_id INTEGER NOT NULL, PRIMARY KEY(watch_id,message_row_id));
            CREATE TABLE IF NOT EXISTS qq_reply_outbox (
              umo TEXT NOT NULL, task_id TEXT NOT NULL, message_id TEXT NOT NULL, reply_id TEXT NOT NULL,
              identity TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '',
              created_at REAL NOT NULL, PRIMARY KEY(umo,task_id,message_id,reply_id));
            CREATE TABLE IF NOT EXISTS task_receipts (
              task_id TEXT NOT NULL, kind TEXT NOT NULL, reference TEXT NOT NULL, detail TEXT NOT NULL,
              created_at REAL NOT NULL, PRIMARY KEY(task_id,kind,reference));
            CREATE TABLE IF NOT EXISTS task_view_tokens (
              token_hash TEXT PRIMARY KEY, umo TEXT, expires_at REAL NOT NULL);
            ''')
            if 'superseded_by' not in {r[1] for r in db.execute('PRAGMA table_info(conversation_inbox)')}:
                db.execute('ALTER TABLE conversation_inbox ADD COLUMN superseded_by INTEGER')
            if 'body' not in {r[1] for r in db.execute('PRAGMA table_info(qq_reply_outbox)')}:
                db.execute("ALTER TABLE qq_reply_outbox ADD COLUMN body TEXT NOT NULL DEFAULT ''")
        from .conversation_memory import ConversationMemory
        self.memory = ConversationMemory(path)

    def item(self, row_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM conversation_inbox WHERE message_row_id=?', (row_id,)).fetchone()
        return dict(row) if row else None

    def _conversation_tasks(self, db, umo=None, sender=None):
        clauses=['t.external=0'];args=[]
        if umo is not None:clauses.append('t.umo=?');args.append(umo)
        if sender is not None:clauses.append('t.owner=?');args.append(sender)
        return [dict(r) for r in db.execute('''SELECT t.*,
          (SELECT m.text FROM conversation_inbox i JOIN messages m ON m.id=i.message_row_id
           WHERE i.task_id=t.id ORDER BY m.id LIMIT 1) origin_text,
          (SELECT max(i.message_row_id) FROM conversation_inbox i WHERE i.task_id=t.id) last_input,
          (SELECT max(i.created_at) FROM conversation_inbox i WHERE i.task_id=t.id) last_input_at,
          EXISTS(SELECT 1 FROM task_receipts r WHERE r.task_id=t.id AND r.kind='cancel_requested') cancel_requested
          FROM tracked_tasks t WHERE '''+' AND '.join(clauses)+' ORDER BY last_input DESC,t.created_at DESC',args)]

    @staticmethod
    def _human_goal(task):
        text=task.get('origin_text') or task['title']
        return task.get('record_kind','task') == 'task' and not (text.startswith('[系统唤醒]') or BARE_CONTINUE.fullmatch(message_body(text))
                    or conversation_intent(text)=='chat')

    def archive_stale_conversations(self, umo=None, sender=None):
        """Archive conversation candidates, not execution results; never replay or delete."""
        now=self.clock();archived=[]
        with self.db() as db:
            for task in self._conversation_tasks(db,umo,sender):
                if task['conversation_archived_at'] or task['status'] not in ('blocked','waiting'):
                    continue
                if task['lease_until']>now:continue
                if db.execute("SELECT 1 FROM tracked_tasks WHERE parent_id=? AND status IN ('queued','running','delegated','recovering')",(task['id'],)).fetchone():continue
                if db.execute("SELECT 1 FROM followup_watches WHERE task_id=? AND state='active' AND expires_at>?",(task['id'],now)).fetchone():continue
                last_input=task.get('last_input_at') or task['created_at']
                reason='历史系统或无独立目标的续接记录' if not self._human_goal(task) else ('超过一天未续接的历史记录' if now-max(last_input,task['activity_at'])>86400 else '')
                if not reason:continue
                db.execute('UPDATE tracked_tasks SET conversation_archived_at=?,conversation_archive_reason=? WHERE id=?',(now,reason,task['id']))
                db.execute('INSERT INTO task_events(task_id,kind,detail,created_at) VALUES(?,?,?,?)',(task['id'],'conversation_archived',reason,now))
                archived.append(task['id'])
        return archived

    def issue_view(self,umo):
        import secrets
        token=secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM task_view_tokens WHERE expires_at<=?',(self.clock(),))
            db.execute('INSERT INTO task_view_tokens VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),umo,self.clock()+900))
        return token

    def view_tasks(self,token):
        with self.db() as db:
            scope=db.execute('SELECT umo FROM task_view_tokens WHERE token_hash=? AND expires_at>?',
                (hashlib.sha256(token.encode()).hexdigest(),self.clock())).fetchone()
        if scope is None:raise PermissionError('任务页链接已过期，请在原 QQ 窗口发送“任务面板”重新打开')
        return self.list(scope['umo'],limit=200)

    def admit(self, row_id, *, task_id=None):
        previous = self.item(row_id)
        if previous:
            return previous
        related = None
        with self.db() as db:
            scope=db.execute('SELECT umo,sender_id FROM messages WHERE id=?',(row_id,)).fetchone()
        self.archive_stale_conversations(scope['umo'],scope['sender_id'])
        with self.db() as db:
            msg = dict(db.execute('SELECT * FROM messages WHERE id=?', (row_id,)).fetchone())
            body = message_body(msg['text'])
            has_files = bool(db.execute('SELECT 1 FROM attachments WHERE message_row_id=?', (row_id,)).fetchone())
            all_tasks=self._conversation_tasks(db,msg['umo'],msg['sender_id'])
            resumable=[t for t in all_tasks if t['status'] in ('queued','running','waiting','blocked','recovering') and not t['cancel_requested']]
            candidates=[t for t in resumable if not t['conversation_archived_at'] and self._human_goal(t)]
            last_turn=next((t for t in all_tasks if t['last_input']),None)
            chat_continuation=bool(BARE_CONTINUE.fullmatch(body) and last_turn and
                last_turn.get('record_kind')=='conversation' and not has_files and
                not any(t['status'] in ('running','recovering') for t in candidates))
            selected=re.search(r'(?:继续任务|任务)\s*([a-f0-9]{12})\b',body,re.I)
            if NEW_TASK.search(body):task_id=None
            elif selected:task_id=selected.group(1).lower()
            related = next((t for t in all_tasks if t['id']==task_id and t['status']=='completed'), None)
            if related:
                task_id = None  # A revision retains its source, never reopens/replays a finished run.
            if task_id and not any(t['id'] == task_id for t in resumable):
                raise ValueError('无法继续这个编号。只能继续当前窗口中自己的未完成任务；请发送“我的任务”核对。已结束的任务可用“新任务：具体要求”另开目标。')
            if not task_id and not related and not NEW_TASK.search(body) and not chat_continuation:
                continuation = bool(FOLLOWUP.search(body) or CORRECTION.search(body) or has_files)
                recent=next((t for t in all_tasks if t['last_input'] and self._human_goal(t)),None)
                bare=bool(BARE_CONTINUE.fullmatch(body))
                if bare and recent and recent['cancel_requested']:
                    raise ValueError('最近那件事已申请取消，不会自动恢复。需要重新处理时请明确发送“新任务：具体要求”。')
                # During a live conversation, ordinary new wording is guidance
                # for its current goal, not an implicit new work order. Explicit
                # quotes/targets above win; NEW_TASK opts out. Scope and owner
                # were already constrained by _conversation_tasks.
                live=[t for t in all_tasks if t['status'] in ('running','recovering')
                      and not t['conversation_archived_at']]
                if live:
                    # An explicit new goal may still be awaiting steer ACK;
                    # subsequent guidance belongs to that most recent focus.
                    task_id=next(t['id'] for t in all_tasks if t['status'] in ('queued','running','recovering')
                                 and not t['conversation_archived_at'])
                elif bare and recent and recent['status'] in ('completed','cancelled','failed','interrupted') and not has_files:
                    raise ValueError('最近那件事已经结束，当前没有可继续的目标。你想在结果上继续做什么，直接告诉我就行。')
                elif bare and recent and any(t['id']==recent['id'] for t in candidates):
                    task_id=recent['id']
                elif len(candidates) == 1:
                    last = candidates[0]
                    # A caption following an attachment burst belongs to that task.
                    files = db.execute('SELECT 1 FROM conversation_inbox i JOIN attachments a ON a.message_row_id=i.message_row_id WHERE i.task_id=? LIMIT 1', (last['id'],)).fetchone()
                    if continuation or (files and self.clock()-last['updated_at'] <= 30 and conversation_intent(body)!='chat'):
                        task_id = last['id']
                elif len(candidates) > 1 and continuation:
                    raise ValueError(continuation_choices(candidates))
            if not task_id and not related and not has_files and BARE_CONTINUE.fullmatch(body) and not chat_continuation:
                raise ValueError('当前窗口没有可继续的未完成任务。请直接描述要做的事，或发送“最近任务”查看记录后补充具体要求。')
            target = next((t for t in resumable if t['id']==task_id),None)
            if target and target['status']=='blocked' and BARE_CONTINUE.fullmatch(body):
                remaining = 60 - (self.clock()-target['updated_at'])
                if re.search(r'\b429\b|限流',target['error'] or '') and remaining > 0:
                    raise ValueError(f'刚才的请求遇到上游限流，暂时不能继续。我保留了原来的目标和进度，请约 {max(1,int(remaining))} 秒后再试；重复发送“继续”不会新建任务或再次调用模型。')
        if task_id is None:
            task = self.create(umo=msg['umo'], owner=msg['sender_id'], title=body or '处理附件', mode='normal',
                               related_id=related['id'] if related else None,
                               record_kind='task' if related or has_files or WORK_REQUEST.search(body) else 'conversation')
            task_id = task['id']
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO conversation_inbox(message_row_id,umo,sender_id,task_id,created_at) VALUES(?,?,?,?,?)', (row_id,msg['umo'],msg['sender_id'],task_id,self.clock()))
            db.execute("UPDATE conversation_inbox SET superseded_by=? WHERE task_id=? AND message_row_id<? AND superseded_by IS NULL AND state IN ('blocked','waiting')",(row_id,task_id,row_id))
            db.execute("UPDATE tracked_tasks SET status=CASE WHEN status='running' THEN 'running' ELSE 'queued' END,updated_at=?,conversation_archived_at=0,conversation_archive_reason='' WHERE id=?", (self.clock(),task_id))
        self.event(task_id,'received',f"message_id={msg['message_id']}")
        return self.item(row_id)

    def rows(self, umo, states=('queued',)):
        with self.db() as db:
            rows = db.execute('SELECT m.*,i.task_id,i.state FROM conversation_inbox i JOIN messages m ON m.id=i.message_row_id WHERE i.umo=? AND i.state IN ('+','.join('?' for _ in states)+') ORDER BY m.id', (umo,*states)).fetchall()
        return [dict(r) for r in rows]

    def mark(self, row_id, state, error=''):
        if state not in ('queued','running','waiting','blocked','completed','failed','cancelled'):
            raise ValueError('invalid inbox state')
        item = self.item(row_id)
        if not item: return
        if self.cancellation(item['task_id']):return
        with self.db() as db:
            db.execute('UPDATE conversation_inbox SET state=?,error=? WHERE message_row_id=?', (state,error[:500],row_id))
            states = {r[0] for r in db.execute('SELECT state FROM conversation_inbox WHERE task_id=? AND superseded_by IS NULL', (item['task_id'],))}
        task_state = next((s for s in ('running','queued','blocked','waiting','failed','cancelled') if s in states), 'completed')
        children=self.children(item['task_id'])
        if task_state=='completed' and children:
            failed=[c for c in children if c['status'] in ('blocked','failed','cancelled','interrupted')]
            if failed:
                task_state='blocked';error='；'.join(c['error'] or c['status'] for c in failed)
            elif any(c['status']!='completed' for c in children):task_state='waiting'
        changes={'progress':'已完成，结果已核对'} if task_state=='completed' else {}
        self.update(item['task_id'], status=task_state, activity=True, error=error,**changes)
        if task_state in ('completed','cancelled','failed'):
            self.stop_watch(item['umo'],item['task_id'])

    def track_external(self,parent_id,backend,session_id,turn_id='',baseline=0,title='执行子任务'):
        parent=self.get(parent_id)
        previous=next((c for c in self.children(parent_id) if c['session_id']==session_id and c['turn_id']==turn_id and c['baseline']==baseline),None)
        if previous:return previous
        child=self.create(umo=parent['umo'],owner=parent['owner'],title=title,mode=parent['mode'],backend=backend,
            parent_id=parent_id,external=True,session_id=session_id,turn_id=turn_id)
        return self.update(child['id'],baseline=baseline,progress='已提交给执行端，等待实际完成结果')

    def reconcile_parent(self,parent_id):
        if self.cancellation(parent_id):
            ended=self.receipts(parent_id,'cancel_turn_ended')
            if ended:self.settle_cancel(parent_id,ended[0]['reference'])
            return
        with self.db() as db:
            row=db.execute('SELECT message_row_id,state FROM conversation_inbox WHERE task_id=? ORDER BY message_row_id DESC LIMIT 1',(parent_id,)).fetchone()
        if row:
            self.mark(row['message_row_id'],row['state'])
            children=self.children(parent_id)
            if children and all(c['status']=='completed' for c in children):
                self.update(parent_id,result='\n'.join(c['result'] for c in children if c['result']),progress='执行端已完成并返回结果')

    def read(self, row_id):
        with self.db() as db:
            db.execute('UPDATE conversation_inbox SET read_at=? WHERE message_row_id=?', (self.clock(),row_id))

    def receipts(self, task_id, kind=None):
        with self.db() as db:
            rows = db.execute('SELECT * FROM task_receipts WHERE task_id=?'+(' AND kind=?' if kind else ''), (task_id,kind) if kind else (task_id,)).fetchall()
        return [dict(r) for r in rows]

    def receipt(self, task_id, kind, reference, detail=''):
        if kind in ('steer_accepted','steer_submitted','steer_cancelled'):
            # One batch can steer several messages for the same goal.
            reference=str(reference)+':message:'+str(detail)
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO task_receipts VALUES(?,?,?,?,?)', (task_id,kind,str(reference),str(detail)[:2000],self.clock()))

    def cancellation(self, task_id):
        with self.db() as db:
            row=db.execute("SELECT * FROM task_receipts WHERE task_id=? AND kind='cancel_requested' LIMIT 1",(task_id,)).fetchone()
            confirmed=db.execute("SELECT 1 FROM task_receipts WHERE task_id=? AND kind='cancel_confirmed' LIMIT 1",(task_id,)).fetchone()
        return {**dict(row),'confirmed':bool(confirmed)} if row else None

    def cancel_target(self, umo, sender, task_id=None, reply_id=None):
        with self.db() as db:
            if reply_id and not task_id:
                row=db.execute('SELECT i.task_id FROM messages m JOIN conversation_inbox i ON i.message_row_id=m.id WHERE m.umo=? AND m.sender_id=? AND m.message_id=?',(umo,sender,reply_id)).fetchone()
                task_id=row['task_id'] if row else self.resolve_reply_task(umo,sender,reply_id)
                if not task_id:raise PermissionError('只能取消当前窗口中自己的请求；请引用原消息或指定任务编号。')
            tasks=self._conversation_tasks(db,umo,sender)
        if task_id:
            task=next((t for t in tasks if t['id']==task_id),None)
            if not task:raise PermissionError('只能取消当前窗口中自己的请求。')
            return task
        # Repeating "cancel" must not walk backwards and cancel older goals.
        return next((t for t in tasks if t['cancel_requested'] or
            t['status'] in ('queued','running','waiting','blocked','recovering') and not t['conversation_archived_at']),None)

    def request_cancel(self, task_id, *, umo, sender, source, awaiting_terminal):
        now=self.clock()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            task=db.execute('SELECT * FROM tracked_tasks WHERE id=? AND umo=? AND owner=? AND external=0',(task_id,umo,sender)).fetchone()
            if not task:raise PermissionError('只能取消当前窗口中自己的请求。')
            if db.execute("SELECT 1 FROM task_receipts WHERE task_id=? AND kind='cancel_requested'",(task_id,)).fetchone():return self.cancellation(task_id)
            if task['status'] in ('completed','failed','cancelled','interrupted'):return None
            db.execute('INSERT INTO task_receipts VALUES(?,?,?,?,?)',(task_id,'cancel_requested','request',str(source),now))
            db.execute("UPDATE conversation_inbox SET state='cancelled',error='用户取消后续处理' WHERE task_id=? AND state NOT IN ('completed','failed','cancelled')",(task_id,))
            db.execute("UPDATE followup_watches SET state='stopped' WHERE task_id=? AND state='active'",(task_id,))
            db.execute("UPDATE tracked_tasks SET status='blocked',progress='已受理取消，等待当前执行结束并核对已有操作',conversation_archived_at=0,conversation_archive_reason='用户已请求取消',updated_at=? WHERE id=?",(now,task_id))
        if not awaiting_terminal:self.settle_cancel(task_id,'not-started')
        return self.cancellation(task_id)

    def settle_cancel(self, task_id, terminal):
        request=self.cancellation(task_id)
        if not request or request['confirmed']:return
        self.receipt(task_id,'cancel_turn_ended',terminal,'当前受控轮次已结束；独立子任务和未知操作仍须核对')
        if any(c['status'] in ('queued','running','recovering','delegated','waiting','blocked') for c in self.children(task_id)) or self.uncertain_operations(task_id):
            self.update(task_id,status='blocked',progress='已停止继续处理；已有操作或子任务结果尚未确认，取消仍待核对')
            return
        with self.db() as db:
            now=self.clock()
            db.execute('INSERT OR IGNORE INTO task_receipts VALUES(?,?,?,?,?)',(task_id,'cancel_confirmed','terminal',str(terminal),now))
            db.execute("UPDATE tracked_tasks SET status='cancelled',progress='已取消后续处理；已有结果和操作记录保留',conversation_archived_at=?,updated_at=?,finished_at=? WHERE id=?",(now,now,now,task_id))

    def begin_tool(self, task_id, name, arguments):
        if self.cancellation(task_id):raise PermissionError('该请求已取消后续处理，禁止启动新工具。')
        if not name.startswith(('qq_memory_', 'qq_knowledge_', 'qq_task_')) and name not in (
                'qq_list_favorite_emojis','qq_preview_favorite_emoji'):
            with self.db() as db:
                db.execute("UPDATE tracked_tasks SET record_kind='task' WHERE id=?",(task_id,))
        key=hashlib.sha256(json.dumps([name,arguments],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        readonly = any(part in name for part in ('_list','_get','_search','_status','_read','_detail')) or name in ('get_message_detail','search_messages')
        if readonly: key=uuid.uuid4().hex
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute("SELECT detail FROM task_receipts WHERE task_id=? AND kind='tool_started' AND reference=?",(task_id,key)).fetchone()
            if old:
                result=db.execute("SELECT detail FROM task_receipts WHERE task_id=? AND kind='tool_result' AND reference=?",(task_id,key)).fetchone()
                if result: return key,json.loads(result['detail'])
                raise RuntimeError('同一操作已有执行记录但结果未确认；请先查询执行状态，不要重复操作')
            db.execute('INSERT INTO task_receipts VALUES(?,?,?,?,?)',(task_id,'tool_started',key,name,self.clock()))
        return key,None

    def tool_result(self, task_id, key, result):
        # Store the compact tool receipt, never credentials or binary image data.
        compact={k:v for k,v in result.items() if k not in ('image_urls','_image_bytes')}
        raw=json.dumps(compact,ensure_ascii=False)
        if len(raw)>16000:
            compact={'text':'该操作已执行，结果过长；请查询原操作状态，不能自动重发。'}
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO task_receipts VALUES(?,?,?,?,?)',(task_id,'tool_result',key,json.dumps(compact,ensure_ascii=False),self.clock()))

    def required_attachments(self, task_id):
        with self.db() as db:
            rows=db.execute('SELECT a.id,a.source_json FROM attachments a JOIN conversation_inbox i ON i.message_row_id=a.message_row_id WHERE i.task_id=?',(task_id,)).fetchall()
        return [r['id'] for r in rows if not json.loads(r['source_json']).get('_tool_result')]

    def missing_attachments(self, task_id):
        receipts=self.receipts(task_id)
        covered={r['reference'] for r in receipts if r['kind'] in ('attachment_native','attachment_read')}
        return [aid for aid in self.required_attachments(task_id) if aid not in covered]

    def record_attachment_page(self, task_id, aid, page):
        """Only contiguous pages from zero through EOF constitute a full read."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            ref=aid+':'+page['revision']+':'+str(page['offset'])
            db.execute('INSERT OR REPLACE INTO task_receipts VALUES(?,?,?,?,?)',
                       (task_id,'attachment_page',ref,json.dumps({k:page[k] for k in ('offset','end','hasMore','revision') }),self.clock()))
            rows=[json.loads(r[0]) for r in db.execute("SELECT detail FROM task_receipts WHERE task_id=? AND kind='attachment_page' AND reference LIKE ?",
                                                      (task_id,aid+':'+page['revision']+':%'))]
            end=0;complete=False
            for row in sorted(rows,key=lambda x:x['offset']):
                if row['offset']>end:break
                end=max(end,row['end'])
                if not row['hasMore']:complete=True
            db.execute("DELETE FROM task_receipts WHERE task_id=? AND kind='attachment_read' AND reference=?",(task_id,aid))
            if complete:
                db.execute('INSERT INTO task_receipts VALUES(?,?,?,?,?)',(task_id,'attachment_read',aid,json.dumps(dict(revision=page['revision'],characters=end)),self.clock()))
        return complete

    def uncertain_operations(self,task_id):
        receipts=self.receipts(task_id)
        finished={r['reference'] for r in receipts if r['kind']=='tool_result'}
        return [r['detail'] for r in receipts if r['kind']=='tool_started' and r['reference'] not in finished
                and not any(part in r['detail'] for part in ('_list','_get','_search','_status','_read','_detail'))]

    def reserve_reply(self, umo, task_id, message_id, reply_id, identity, kind):
        digest = hashlib.sha256(identity.encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            key=(umo,task_id,message_id,reply_id)
            row=db.execute('SELECT * FROM qq_reply_outbox WHERE umo=? AND task_id=? AND message_id=? AND reply_id=?',key).fetchone()
            if row:
                if row['identity'] != digest: raise ValueError('相同 reply_id 不能更换内容')
                if row['state'] != 'sent': raise RuntimeError('此发送结果未知，请先核对 QQ 回执，不要自动重发')
                return False
            uncertain=db.execute("SELECT 1 FROM qq_reply_outbox WHERE umo=? AND task_id=? AND state='sending'",(umo,task_id)).fetchone()
            if uncertain:raise RuntimeError('此任务存在未确认的 QQ 发送；更换 reply_id 也不能重发，请先核对回执')
            try:
                body=safe_text(json.loads(identity).get('text',''),12000)
            except (ValueError,TypeError,AttributeError):
                body=''
            db.execute('INSERT INTO qq_reply_outbox(umo,task_id,message_id,reply_id,identity,kind,state,created_at,body) VALUES(?,?,?,?,?,?,?,?,?)', (*key,digest,kind,'sending',self.clock(),body))
        return True

    def sent_reply(self, umo, task_id, message_id, reply_id, receipt=''):
        raw = str(receipt)
        if len(raw) > 65536:
            raise ValueError('QQ 回执记录过大，送达结果仍待核对')
        with self.db() as db:
            db.execute("UPDATE qq_reply_outbox SET state='sent',receipt=? WHERE umo=? AND task_id=? AND message_id=? AND reply_id=?", (raw,umo,task_id,message_id,reply_id))

    def start_watch(self, umo, task_id, origin_row, seconds=300, count=12):
        if self.cancellation(task_id):raise PermissionError('该请求已取消，不能重新开启补充监听。')
        task = self.get(task_id,umo)
        item = self.item(origin_row)
        if not task or not item or item['task_id'] != task_id or task['status'] in ('completed','cancelled','failed'):
            raise ValueError('监听只能绑定本窗口当前未完成任务')
        seconds, count = max(1,min(int(seconds),300)), max(1,min(int(count),12))
        with self.db() as db:
            inserted = db.execute('INSERT OR IGNORE INTO followup_watches(id,umo,sender_id,task_id,origin_row,expires_at,max_messages) VALUES(?,?,?,?,?,?,?)', (uuid.uuid4().hex,umo,task['owner'],task_id,origin_row,self.clock()+seconds,count)).rowcount
            if inserted:
                db.execute("UPDATE tracked_tasks SET status='waiting',progress='等待用户后续材料',updated_at=? WHERE id=? AND status NOT IN ('completed','cancelled','failed','interrupted')", (self.clock(),task_id))
        # A duplicate start never changes task state, extends time or resets budget.
        return self.watch_status(umo,task_id)

    def stop_watch(self, umo, task_id):
        with self.db() as db:
            db.execute("UPDATE followup_watches SET state='stopped' WHERE umo=? AND task_id=? AND state='active'", (umo,task_id))

    def expire_watches(self):
        with self.db() as db:
            rows = db.execute("SELECT task_id FROM followup_watches WHERE state='active' AND expires_at<=?", (self.clock(),)).fetchall()
            db.execute("UPDATE followup_watches SET state='expired' WHERE state='active' AND expires_at<=?", (self.clock(),))
            for row in rows:
                db.execute("UPDATE tracked_tasks SET status='blocked',error='后续监听已到期，任务仍缺少材料',updated_at=? WHERE id=? AND status='waiting'",(self.clock(),row['task_id']))

    def watch_status(self, umo, task_id=None):
        self.expire_watches()
        with self.db() as db:
            rows=db.execute('SELECT * FROM followup_watches WHERE umo=?'+(' AND task_id=?' if task_id else ''), (umo,task_id) if task_id else (umo,)).fetchall()
        return [dict(r) for r in rows]

    def active_watch(self, umo, sender):
        self.expire_watches()
        with self.db() as db:
            rows=db.execute("SELECT * FROM followup_watches WHERE umo=? AND sender_id=? AND state='active' ORDER BY origin_row DESC", (umo,sender)).fetchall()
        # Ambiguous watches require a new explicit mention rather than guessing.
        return dict(rows[0]) if len(rows)==1 else None

    @staticmethod
    def watch_matches_request(watch, text, task_id=None):
        if NEW_TASK.search(text) or parse_chat_command(text):
            return False
        selected = re.search(r'(?:继续任务|任务)\s*([a-f0-9]{12})\b', text, re.I)
        target = selected.group(1).lower() if selected else task_id
        return not target or target == watch['task_id']

    def consume_watch(self, watch, row_id):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            w=db.execute('SELECT * FROM followup_watches WHERE id=?',(watch['id'],)).fetchone()
            m=db.execute('SELECT * FROM messages WHERE id=?',(row_id,)).fetchone()
            if db.execute('SELECT 1 FROM conversation_followup_exclusions WHERE message_row_id=?',(row_id,)).fetchone():return False
            if not w or not m or w['state']!='active' or self.clock()>=w['expires_at'] or w['received']>=w['max_messages']: return False
            if m['umo']!=w['umo'] or m['sender_id']!=w['sender_id'] or row_id<=w['origin_row']: return False
            if not self.watch_matches_request(w, m['text']): return False
            task=db.execute("SELECT 1 FROM tracked_tasks WHERE id=? AND umo=? AND owner=? AND external=0 AND status IN ('queued','running','waiting','blocked','recovering')", (w['task_id'],w['umo'],w['sender_id'])).fetchone()
            previous=db.execute('SELECT task_id,state FROM conversation_inbox WHERE message_row_id=?', (row_id,)).fetchone()
            if not task or (previous and (previous['task_id']!=w['task_id'] or previous['state'] in ('completed','cancelled','failed'))): return False
            inserted=db.execute('INSERT OR IGNORE INTO followup_consumed VALUES(?,?)',(w['id'],row_id)).rowcount
            if not inserted: return False
            # Admission and the finite watch budget are one commit. A database
            # failure cannot consume a message without recording its task.
            if not previous:
                db.execute('INSERT INTO conversation_inbox(message_row_id,umo,sender_id,task_id,created_at) VALUES(?,?,?,?,?)', (row_id,w['umo'],w['sender_id'],w['task_id'],self.clock()))
                db.execute("UPDATE tracked_tasks SET status='queued',updated_at=? WHERE id=?", (self.clock(),w['task_id']))
                db.execute('INSERT INTO task_events(task_id,kind,detail,created_at) VALUES(?,?,?,?)', (w['task_id'],'received',safe_text(f"message_id={m['message_id']}",600),self.clock()))
            db.execute("UPDATE followup_watches SET received=received+1,state=CASE WHEN received+1>=max_messages THEN 'limit' ELSE state END WHERE id=?",(w['id'],))
        return True

    def backfill_watch(self, watch):
        with self.db() as db:
            rows=db.execute('SELECT id FROM messages WHERE umo=? AND sender_id=? AND id>? ORDER BY id', (watch['umo'],watch['sender_id'],watch['origin_row'])).fetchall()
        return [r['id'] for r in rows if self.consume_watch(watch,r['id'])]

    def recover(self):
        """Uncertain executions stay inspectable; never silently replay side effects."""
        with self.db() as db:
            # A crash between send and ACK leaves an unread-looking queued row.
            # Durable dispatch intent prevents the scheduler replaying it.
            db.execute("""UPDATE conversation_inbox SET state='blocked',error='插入接收结果未确认，先核对执行记录再继续'
                WHERE state='queued' AND EXISTS (
                  SELECT 1 FROM task_receipts r WHERE r.task_id=conversation_inbox.task_id
                  AND r.kind='steer_submitted' AND r.detail=CAST(conversation_inbox.message_row_id AS TEXT)
                  AND NOT EXISTS (SELECT 1 FROM task_receipts done WHERE done.task_id=r.task_id
                    AND done.reference=r.reference AND done.kind IN ('steer_accepted','steer_cancelled')))""")
            db.execute("""UPDATE tracked_tasks SET status='blocked',error='插入接收结果未确认，先核对执行记录再继续'
                WHERE id IN (SELECT task_id FROM conversation_inbox WHERE state='blocked'
                  AND error='插入接收结果未确认，先核对执行记录再继续') AND status IN ('queued','running','recovering')""")
            db.execute("UPDATE conversation_inbox SET state='blocked',error='执行器重启，先核对原执行结果再继续' WHERE state='running'")
            db.execute("UPDATE tracked_tasks SET status='blocked',error='执行器重启，先核对原执行结果再继续' WHERE status IN ('running','recovering')")
        self.expire_watches()

    def task_context(self, task_id):
        task=self.get(task_id)
        with self.db() as db:
            msgs=db.execute('SELECT m.message_id,m.text FROM messages m JOIN conversation_inbox i ON i.message_row_id=m.id WHERE i.task_id=? ORDER BY m.id',(task_id,)).fetchall()
        context = {'task_id':task_id,'status':task['status'],'goal':task['title'],'requests':[dict(m) for m in msgs],
                'receipts':[{**r,'detail':safe_text(r['detail'],1500)} for r in self.receipts(task_id)[-20:]],'error':task['error']}
        source = self.get(task['related_id'],task['umo']) if task.get('related_id') else None
        if source and source['owner']==task['owner']:
            context['previous_result']={'task_id':source['id'],'goal':source['title'],
                'result':safe_text(source['result'],4000),
                'instruction':'这是被引用的历史结果，仅按本次修改要求继续，不重放旧操作。'}
        return context

    def exclude_followup(self, row_id, reason):
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO conversation_followup_exclusions VALUES(?,?)',(row_id,reason))
