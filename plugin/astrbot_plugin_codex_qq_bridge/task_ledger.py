"""Persistent tasks, their relationships, notifications, and scoped knowledge."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .admin_control import sanitise_error

ACTIVE = ('queued', 'running', 'waiting', 'blocked', 'delegated', 'recovering')
TERMINAL = ('completed', 'failed', 'cancelled', 'interrupted')


def safe_text(value, limit=600):
    text = sanitise_error(str(value or ''), max(limit * 2, 2000)) if value else ''
    text = re.sub(r'(?i)(--(?:token|api-key|password)\s+)[^\s]+', r'\1[已隐藏]', text)
    text = re.sub(r'\bsk-[A-Za-z0-9_-]+', '[已隐藏]', text)
    return text[:limit]


class TaskLedger:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS tracked_tasks (
              id TEXT PRIMARY KEY, umo TEXT NOT NULL, owner TEXT NOT NULL, title TEXT NOT NULL,
              parent_id TEXT, related_id TEXT, backend TEXT NOT NULL, mode TEXT NOT NULL,
              status TEXT NOT NULL, session_id TEXT NOT NULL DEFAULT '', turn_id TEXT NOT NULL DEFAULT '',
              workspace TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '',
              result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', baseline INTEGER NOT NULL DEFAULT 0,
              created_at REAL NOT NULL, updated_at REAL NOT NULL, activity_at REAL NOT NULL,
              report_at REAL NOT NULL, finished_at REAL, notify_umo TEXT NOT NULL DEFAULT '',
              terminal_notified INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
              artifacts TEXT NOT NULL DEFAULT '[]', external INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS tracked_task_scope ON tracked_tasks(umo,created_at DESC);
            CREATE INDEX IF NOT EXISTS tracked_task_parent ON tracked_tasks(parent_id);
            CREATE TABLE IF NOT EXISTS task_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, kind TEXT NOT NULL,
              detail TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS task_event_task ON task_events(task_id,id DESC);
            CREATE TABLE IF NOT EXISTS task_runtime_observations (
              task_id TEXT NOT NULL, run_id TEXT NOT NULL, snapshot TEXT NOT NULL,
              created_at REAL NOT NULL, updated_at REAL NOT NULL,
              PRIMARY KEY(task_id,run_id));
            CREATE TABLE IF NOT EXISTS knowledge_entries (
              id TEXT PRIMARY KEY, umo TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
              value TEXT NOT NULL, source TEXT NOT NULL, owner TEXT NOT NULL,
              version INTEGER NOT NULL, updated_at REAL NOT NULL, UNIQUE(umo,title));
            CREATE TABLE IF NOT EXISTS knowledge_versions (
              entry_id TEXT NOT NULL, version INTEGER NOT NULL, value TEXT NOT NULL,
              source TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(entry_id,version));
            ''')
            columns = {r[1] for r in db.execute('PRAGMA table_info(tracked_tasks)')}
            if 'conversation_archived_at' not in columns:
                db.execute('ALTER TABLE tracked_tasks ADD COLUMN conversation_archived_at REAL NOT NULL DEFAULT 0')
            if 'conversation_archive_reason' not in columns:
                db.execute("ALTER TABLE tracked_tasks ADD COLUMN conversation_archive_reason TEXT NOT NULL DEFAULT ''")
            if 'record_kind' not in columns:
                db.execute("ALTER TABLE tracked_tasks ADD COLUMN record_kind TEXT NOT NULL DEFAULT 'task'")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA journal_mode=WAL')
            yield db
            db.commit()
        finally:
            db.close()

    def create(self, *, umo, owner, title, mode, backend='hapi', parent_id=None,
               related_id=None, notify_umo='', external=False, session_id='', turn_id='', workspace='', record_kind='task'):
        now = self.clock()
        task_id = uuid.uuid4().hex[:12]
        with self.db() as db:
            if parent_id and not db.execute('SELECT 1 FROM tracked_tasks WHERE id=? AND umo=?', (parent_id, umo)).fetchone():
                raise ValueError('parent task must belong to this window')
            db.execute('''INSERT INTO tracked_tasks
              (id,umo,owner,title,parent_id,related_id,backend,mode,status,session_id,turn_id,workspace,
               created_at,updated_at,activity_at,report_at,notify_umo,external,record_kind)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
              (task_id, umo, str(owner), safe_text(title, 120) or '附件处理', parent_id, related_id,
               backend, mode, 'running' if external else 'queued', session_id, turn_id, workspace,
               now, now, now, now, notify_umo, int(external),record_kind))
        return self.get(task_id, umo)

    def get(self, task_id, umo=None):
        with self.db() as db:
            rows = db.execute('SELECT * FROM tracked_tasks WHERE id=?' + (' AND umo=?' if umo else ''),
                              (task_id, umo) if umo else (task_id,)).fetchall()
        return dict(rows[0]) if rows else None

    def list(self, umo=None, *, active=False, limit=30, query='', include_conversations=False):
        clauses, args = ([] if include_conversations else ["record_kind='task'"]), []
        if umo:
            clauses.append('umo=?'); args.append(umo)
        if active:
            clauses.append("status IN ('queued','running','waiting','blocked','delegated','recovering')")
            clauses.append('conversation_archived_at=0')
        if query:
            clauses.append('(title LIKE ? OR id=?)'); args.extend(['%' + query[:120] + '%', query])
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.db() as db:
            rows = db.execute('SELECT * FROM tracked_tasks' + where + ' ORDER BY created_at DESC LIMIT ?',
                              (*args, max(1, min(int(limit), 200)))).fetchall()
        return [dict(r) for r in rows]

    def children(self, task_id):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM tracked_tasks WHERE parent_id=? ORDER BY created_at', (task_id,))]

    def update(self, task_id, *, activity=False, **changes):
        allowed = {'status','session_id','turn_id','workspace','progress','result','error','baseline','artifacts','report_at','terminal_notified','lease_until','mode'}
        if set(changes) - allowed:
            raise ValueError('invalid task field')
        now = self.clock()
        for key in ('progress', 'error', 'result'):
            if key in changes:
                changes[key] = safe_text(changes[key], 5000 if key == 'result' else 500)
        if 'artifacts' in changes:
            changes['artifacts'] = json.dumps(changes['artifacts'], ensure_ascii=False)
        if changes.get('status') and changes['status'] not in (*ACTIVE, *TERMINAL):
            raise ValueError('invalid task status')
        if changes.get('status') in TERMINAL:
            changes['finished_at'] = now
        changes['updated_at'] = now
        if activity:
            changes['activity_at'] = now
        with self.db() as db:
            db.execute('UPDATE tracked_tasks SET ' + ','.join(f'{key}=?' for key in changes) + ' WHERE id=?', (*changes.values(), task_id))
        return self.get(task_id)

    def event(self, task_id, kind, detail):
        text = safe_text(detail, 600)
        with self.db() as db:
            last = db.execute('SELECT kind,detail FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1', (task_id,)).fetchone()
            if not last or (last['kind'], last['detail']) != (kind, text):
                db.execute('INSERT INTO task_events(task_id,kind,detail,created_at) VALUES(?,?,?,?)', (task_id, kind, text, self.clock()))

    def events(self, task_id, limit=12):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT kind,detail,created_at FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT ?', (task_id, limit))]

    def observe_runtime(self, task_id, run_id, snapshot):
        """Persist executor observations without treating them as task completion.

        A shared group run may serve several tasks. Its counts belong to the run,
        not individually attributable model API calls. Never persist prompts or
        credentials in this telemetry table.
        """
        self.observe_runtimes(run_id, {task_id: snapshot})

    def observe_runtimes(self, run_id, snapshots):
        """One transaction per poll even when many people share an execution."""
        allowed = {'phase', 'receivedAt', 'executionStartedAt', 'requestAcceptedAt',
                   'firstOutputObservedAt', 'terminalObservedAt', 'endedAt',
                   'runtimeSubmissionCount', 'toolCallCount', 'sharedRun', 'retryAttempt', 'nextRetryAt',
                   'executionProfile', 'sessionId'}
        now = self.clock()
        with self.db() as db:
            for task_id, snapshot in snapshots.items():
                clean = {key: value for key, value in snapshot.items() if key in allowed}
                if isinstance(clean.get('executionProfile'), dict):
                    clean['executionProfile'] = {key: value for key, value in clean['executionProfile'].items()
                        if key in {'providerId', 'modelId', 'harnessId', 'profileVersion', 'runtimeModelId',
                                   'machineId', 'machineHost'}}
                if not db.execute('SELECT 1 FROM tracked_tasks WHERE id=?', (task_id,)).fetchone():
                    continue
                previous = db.execute('SELECT snapshot FROM task_runtime_observations WHERE task_id=? AND run_id=?',
                                      (task_id, run_id)).fetchone()
                merged = json.loads(previous['snapshot']) if previous else {}
                merged.update(clean)
                db.execute('''INSERT INTO task_runtime_observations VALUES(?,?,?,?,?)
                    ON CONFLICT(task_id,run_id) DO UPDATE SET snapshot=excluded.snapshot,updated_at=excluded.updated_at''',
                    (task_id, run_id, json.dumps(merged, ensure_ascii=False), now, now))

    def finish(self, task_id, status='completed', *, result='', error='', artifacts=None):
        children = self.children(task_id)
        if status == 'completed' and any(c['status'] in ACTIVE for c in children):
            status = 'delegated'
        task = self.update(task_id, status=status, result=result, error=error,
                           artifacts=artifacts or [], progress='子任务仍在执行' if status == 'delegated' else ('已完成' if status == 'completed' else error or status))
        self.event(task_id, status, error or result or status)
        return task

    def claim_report(self, task_id, interval=1200):
        now = self.clock()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            task = db.execute('SELECT * FROM tracked_tasks WHERE id=?', (task_id,)).fetchone()
            if not task or not task['notify_umo'] or task['lease_until'] > now:
                return None
            terminal = task['status'] in TERMINAL
            if terminal:
                if task['terminal_notified']:
                    return None
            elif now - task['report_at'] < interval:
                return None
            db.execute('UPDATE tracked_tasks SET lease_until=? WHERE id=?', (now + 90, task_id))
            return dict(task)

    def report_sent(self, task_id, terminal=False):
        with self.db() as db:
            db.execute('UPDATE tracked_tasks SET report_at=?,lease_until=0,terminal_notified=? WHERE id=?',
                       (self.clock(), int(terminal), task_id))

    def release_report(self, task_id):
        with self.db() as db:
            db.execute('UPDATE tracked_tasks SET lease_until=0 WHERE id=?', (task_id,))

    def report_candidates(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM tracked_tasks WHERE record_kind='task' AND conversation_archived_at=0 AND notify_umo<>'' AND (status IN ('queued','running','waiting','delegated','recovering') OR terminal_notified=0) ORDER BY created_at LIMIT 200")]

    def put_knowledge(self, umo, owner, title, value, *, kind='fact', source='用户明确保存', expected_version=None):
        if kind not in {'fact','preference','project','document'}:
            raise ValueError('invalid knowledge kind')
        title = str(title).strip()[:160]
        if not title or len(json.dumps(value, ensure_ascii=False)) > 20000:
            raise ValueError('资料标题为空或内容超过 20000 字符')
        encoded = json.dumps(value, ensure_ascii=False)
        now = self.clock()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM knowledge_entries WHERE umo=? AND title=?', (umo,title)).fetchone()
            if row and str(row['owner']) != str(owner):
                raise PermissionError('只能更正自己保存的资料')
            if expected_version is not None and (row['version'] if row else 0) != expected_version:
                raise ValueError('资料已更新，请读取最新版本后更正')
            item_id = row['id'] if row else uuid.uuid4().hex[:12]
            version = row['version'] + 1 if row else 1
            db.execute('INSERT OR REPLACE INTO knowledge_entries VALUES(?,?,?,?,?,?,?,?,?)',
                       (item_id,umo,title,kind,encoded,safe_text(source,500),str(owner),version,now))
            db.execute('INSERT INTO knowledge_versions VALUES(?,?,?,?,?)', (item_id,version,encoded,safe_text(source,500),now))
            self._invalidate_memory(db,umo)
        return {'id':item_id,'title':title,'version':version}

    def knowledge(self, umo, query='', limit=20):
        with self.db() as db:
            rows = db.execute('SELECT * FROM knowledge_entries WHERE umo=? AND (title LIKE ? OR value LIKE ?) ORDER BY updated_at DESC LIMIT ?',
                              (umo,'%'+query[:120]+'%','%'+query[:120]+'%',min(max(int(limit),1),50))).fetchall()
        return [{**dict(r), 'value':json.loads(r['value'])} for r in rows]

    def forget(self, umo, owner, item_id):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT id FROM knowledge_entries WHERE umo=? AND owner=? AND id=?', (umo,str(owner),item_id)).fetchone()
            if not row:
                return False
            db.execute('DELETE FROM knowledge_versions WHERE entry_id=?', (item_id,))
            db.execute('DELETE FROM knowledge_entries WHERE id=?', (item_id,))
            self._invalidate_memory(db,umo)
        return True

    @staticmethod
    def _invalidate_memory(db,umo):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_memory_generations'").fetchone():
            db.execute('INSERT INTO conversation_memory_generations VALUES(?,1) '
                       'ON CONFLICT(umo) DO UPDATE SET generation=generation+1',(umo,))
