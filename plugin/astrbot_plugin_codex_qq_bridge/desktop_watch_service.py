"""Durable opt-in desktop watches; failed or uncertain sends are never replayed."""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time
import uuid
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from .task_ledger import safe_text


class DesktopWatchStore:
    def __init__(self, path, admin_qq, clock=time.time):
        self.path, self.admin_qq, self.clock = Path(path), str(admin_qq), clock
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS managed_desktop_watches (
              id TEXT PRIMARY KEY, umo TEXT NOT NULL, thread_id TEXT NOT NULL, title TEXT NOT NULL,
              turn_id TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'watching',
              auto_resume INTEGER NOT NULL, expires_at REAL NOT NULL, created_at REAL NOT NULL,
              next_poll REAL NOT NULL DEFAULT 0, next_progress REAL NOT NULL DEFAULT 0,
              outage_at REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
              UNIQUE(umo,thread_id));
            CREATE TABLE IF NOT EXISTS managed_desktop_resumes (
              watch_id TEXT NOT NULL, turn_id TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE,
              status TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(watch_id,turn_id));
            CREATE TABLE IF NOT EXISTS managed_desktop_notices (
              watch_id TEXT NOT NULL, notice_key TEXT NOT NULL, text TEXT NOT NULL,
              state TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
              PRIMARY KEY(watch_id,notice_key));
            ''')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def allowed(self, umo):
        parts = str(umo).split(':', 2)
        return len(parts) == 3 and parts[1:] == ['FriendMessage', self.admin_qq]

    def register(self, umo, thread_id, title, *, auto_resume=False, expires_at=None):
        if not self.allowed(umo):
            raise PermissionError('桌面监控仅限管理员私聊')
        thread_id = str(uuid.UUID(thread_id))
        now = self.clock()
        expiry = min(float(expires_at or now + 43200), now + 43200)
        if expiry <= now:
            raise ValueError('监控截止时间已过')
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO managed_desktop_watches(id,umo,thread_id,title,auto_resume,expires_at,created_at) VALUES(?,?,?,?,?,?,?)',
                       (uuid.uuid4().hex,umo,thread_id,safe_text(title,100),int(bool(auto_resume)),expiry,now))
            return dict(db.execute('SELECT * FROM managed_desktop_watches WHERE umo=? AND thread_id=?',(umo,thread_id)).fetchone())

    def rows(self, umo=None):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM managed_desktop_watches'+(' WHERE umo=?' if umo else '')+' ORDER BY created_at,id', (umo,) if umo else ())]

    def snapshot(self, *, running, umo=None):
        """Operator projection; excludes message bodies, QQ targets and send tokens."""
        now = self.clock()
        if umo is not None and not self.allowed(umo):
            raise PermissionError('桌面监控仅限管理员私聊')
        iso = lambda value: datetime.fromtimestamp(value, timezone.utc).isoformat()
        with self.db() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM managed_desktop_watches') if self.allowed(r['umo']) and (umo is None or r['umo']==umo)]
            rows.sort(key=lambda r: (r['state']=='watching' and r['expires_at']>now, r['created_at'], r['id']), reverse=True)
            watches = []
            for row in rows[:12]:
                resumes = dict(db.execute('SELECT status,count(*) FROM managed_desktop_resumes WHERE watch_id=? GROUP BY status',(row['id'],)).fetchall())
                pending, latest = db.execute("SELECT sum(state='sending'),max(CASE WHEN state='sent' THEN created_at END) FROM managed_desktop_notices WHERE watch_id=?",(row['id'],)).fetchone()
                watches.append(dict(id=row['id'],title=safe_text(row['title'],100),
                    state='expired' if row['state']=='watching' and row['expires_at']<=now else row['state'],
                    autoResume=bool(row['auto_resume'] and row['state']=='watching' and row['expires_at']>now),expiresAt=iso(row['expires_at']),
                    connectionUnconfirmed=bool(row['last_error']),resumeConfirmed=resumes.get('confirmed',0),
                    resumeUnconfirmed=resumes.get('reserved',0)+resumes.get('unknown',0),noticeUnconfirmed=pending or 0,
                    lastNoticeAt=iso(latest) if latest is not None else None))
        return dict(available=True,workerState='running' if running else 'stopped',observedAt=iso(now),
                    total=len(rows),hasMore=len(rows)>len(watches),watches=watches)

    def update(self, watch_id, **changes):
        if set(changes) - {'turn_id','state','next_poll','next_progress','outage_at','last_error'}:
            raise ValueError('invalid watch update')
        with self.db() as db:
            db.execute('UPDATE managed_desktop_watches SET '+','.join(k+'=?' for k in changes)+' WHERE id=?',(*changes.values(),watch_id))

    def stop(self, umo):
        if not self.allowed(umo):
            raise PermissionError('桌面监控仅限管理员私聊')
        with self.db() as db:
            return db.execute("UPDATE managed_desktop_watches SET state='stopped' WHERE umo=? AND state='watching'",(umo,)).rowcount

    def reserve_resume(self, row, turn_id):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM managed_desktop_resumes WHERE watch_id=? AND turn_id=?',(row['id'],turn_id)).fetchone()
            if previous:
                return dict(previous), False
            current = db.execute('SELECT * FROM managed_desktop_watches WHERE id=?',(row['id'],)).fetchone()
            count = db.execute('SELECT count(*) FROM managed_desktop_resumes WHERE watch_id=?',(row['id'],)).fetchone()[0]
            latest = db.execute('SELECT max(created_at) FROM managed_desktop_resumes WHERE watch_id=?',(row['id'],)).fetchone()[0]
            now = self.clock()
            if not current or current['state'] != 'watching' or not current['auto_resume'] or now >= current['expires_at'] or count >= 3:
                return None, False
            if latest is not None and now - latest < 60:
                return {'status':'cooldown'}, False
            request_id = str(uuid.uuid4())
            db.execute('INSERT INTO managed_desktop_resumes VALUES(?,?,?,?,?)',(row['id'],turn_id,request_id,'reserved',now))
            return {'request_id':request_id,'status':'reserved','created_at':now}, True

    def resume_result(self, row, turn_id, status):
        with self.db() as db:
            db.execute('UPDATE managed_desktop_resumes SET status=? WHERE watch_id=? AND turn_id=?',(status,row['id'],turn_id))


class DesktopWatchService:
    def __init__(self, store, desktop, transport, *, keep_awake=True, progress_interval=120, audit=None):
        self.store, self.desktop, self.transport = store, desktop, transport
        self.keep_awake, self.progress_interval = keep_awake, max(30,progress_interval)
        self.audit = audit or (lambda *args, **kwargs: None)
        self.lease_id, self.next_awake, self.awake_owned = str(uuid.uuid4()), 0, False
        self.io_timeout = 30
        self.renewal_interval = 5
        self.poll_gate, self.awake_lock = asyncio.Semaphore(4), asyncio.Lock()

    async def notice(self, row, key, text):
        """Persist reservation before sending; reconcile uncertain receipts read-only."""
        text = '\n'.join(safe_text(line,3000) for line in str(text).splitlines())[:3000]
        with self.store.db() as db:
            unknown = db.execute("SELECT * FROM managed_desktop_notices WHERE watch_id=? AND state='sending' ORDER BY created_at LIMIT 1",(row['id'],)).fetchone()
            old = db.execute('SELECT state FROM managed_desktop_notices WHERE watch_id=? AND notice_key=?',(row['id'],key)).fetchone()
        if unknown:
            try:
                receipt = await asyncio.wait_for(self.transport.lookup(row['umo'],unknown['text']),self.io_timeout)
            except Exception:
                return False
            if not receipt or isinstance(receipt,bool):
                return False
            with self.store.db() as db:
                db.execute("UPDATE managed_desktop_notices SET state='sent',receipt=? WHERE watch_id=? AND notice_key=?",(str(receipt),row['id'],unknown['notice_key']))
            if unknown['notice_key'] == key:
                return True
        if old:
            return old['state'] == 'sent'
        try:
            await asyncio.wait_for(self.transport.prepare(row['umo']),self.io_timeout)
        except Exception:
            return False
        with self.store.db() as db:
            current = db.execute('SELECT state,expires_at FROM managed_desktop_watches WHERE id=?',(row['id'],)).fetchone()
            if not current or current['state']!='watching' or (key!='expired' and current['expires_at']<=self.store.clock()):
                return False
            inserted = db.execute("INSERT OR IGNORE INTO managed_desktop_notices VALUES(?,?,?,'sending','',?)",(row['id'],key,text,self.store.clock())).rowcount
        if not inserted:
            return False
        try:
            receipt = await asyncio.wait_for(self.transport.send(row['umo'],text),self.io_timeout)
            if not receipt or isinstance(receipt,bool):
                raise RuntimeError('QQ receipt unavailable')
        except Exception as exc:
            self.audit('desktop_watch_send_unknown',type(exc).__name__,umo=row['umo'])
            return False
        with self.store.db() as db:
            db.execute("UPDATE managed_desktop_notices SET state='sent',receipt=? WHERE watch_id=? AND notice_key=?",(str(receipt),row['id'],key))
        return True

    async def poll(self, row):
        now = self.store.clock()
        if not self.store.allowed(row['umo']):
            self.store.update(row['id'],state='stopped',last_error='管理员配置已改变')
            return
        if now >= row['expires_at']:
            if await self.notice(row,'expired',f"桌面监控到期 · {row['title']}\n已停止自动续接。"):
                self.store.update(row['id'],state='expired')
            return
        try:
            snapshot = await asyncio.wait_for(self.desktop.thread_status(row['thread_id']),60)
            if snapshot.get('status_known') is not True or type(snapshot.get('active')) is not bool:
                raise RuntimeError(snapshot.get('status_error') or '实时状态未知')
        except Exception as exc:
            current = next((r for r in self.store.rows(row['umo']) if r['id']==row['id']),None)
            if not current or current['state']!='watching':
                return
            started = row['outage_at'] or now
            self.store.update(row['id'],outage_at=started,next_poll=now+30,last_error=safe_text(exc,250))
            if now-started >= 60:
                await self.notice(row,'outage:'+str(started),f"监控连接暂不可用 · {row['title']}\n正在重连，尚不能判断任务是否中断，不发送继续请求。")
            return
        current = next((r for r in self.store.rows(row['umo']) if r['id']==row['id']),None)
        if not current or current['state'] != 'watching':
            return
        self.store.update(row['id'],outage_at=0,last_error='',next_poll=now+10)
        turn_id = str(snapshot.get('turn_id') or '')
        label = row['title'] or row['thread_id'][:8]
        status = str(snapshot.get('turn_status') or '').lower()
        if snapshot['active']:
            self.store.update(row['id'],turn_id=turn_id)
            commentary = str(snapshot.get('latest_commentary') or '').strip()
            if commentary and now >= row['next_progress']:
                key = 'progress:'+hashlib.sha256((turn_id+commentary).encode()).hexdigest()
                if await self.notice(row,key,f'工作进展 · {label}\n{commentary[:1800]}'):
                    self.store.update(row['id'],next_progress=now+self.progress_interval)
            return
        if status == 'failed' and snapshot.get('network_retryable') is True and row['auto_resume']:
            attempt, fresh = self.store.reserve_resume(row,turn_id)
            if attempt and attempt['status'] == 'cooldown':
                self.store.update(row['id'],next_poll=now+30)
                return
            if attempt:
                if fresh:
                    try:
                        result = await self.desktop.resume_network_turn(row['thread_id'],turn_id,attempt['request_id'])
                        outcome = result.get('status','unknown')
                    except Exception:
                        outcome = 'unknown'
                    self.store.resume_result(row,turn_id,outcome)
                else:
                    outcome = attempt['status']
                if outcome == 'confirmed':
                    await self.notice(row,'resume:'+turn_id,f'网络失败后继续 · {label}\n已提交一次“继续工作”，等待新的执行进展。')
                    if now-attempt['created_at'] <= 120:
                        return
                elif outcome in ('reserved','unknown'):
                    await self.notice(row,'resume-unknown:'+turn_id,f'继续请求待核对 · {label}\n发送结果未确认，不会自动重复发送。可在电脑上核对该对话。')
                    return
                elif outcome == 'skipped':
                    # State may have changed between polling and guarded dispatch.
                    self.store.update(row['id'],next_poll=now+10)
                    if now-attempt['created_at'] <= 120:
                        return
        if status in ('completed','failed','interrupted','cancelled'):
            heading = {'completed':'对话本轮已结束','failed':'工作受阻','interrupted':'工作已停止','cancelled':'工作已停止'}[status]
            detail = str(snapshot.get('final_response') or snapshot.get('error') or '该轮次已结束。')
            if status != 'completed':
                detail += '\n没有再次自动续接；可在电脑上核对原因。'
            if await self.notice(row,'terminal:'+turn_id+':'+status,f'{heading} · {label}\n{detail[:2400]}'):
                self.store.update(row['id'],state=status,turn_id=turn_id)

    async def tick(self):
        await self.refresh_awake()
        rows = [r for r in self.store.rows() if r['state']=='watching']
        now = self.store.clock()
        async def check(row):
            async with self.poll_gate:
                current = next((r for r in self.store.rows(row['umo']) if r['id']==row['id']),None)
                if not current or current['state']!='watching':return
                try:
                    await self.poll(current)
                except Exception as exc:
                    self.store.update(row['id'],next_poll=self.store.clock()+30,last_error=safe_text(exc,250))
                    self.audit('desktop_watch_poll_error',type(exc).__name__,umo=row['umo'])
        await asyncio.gather(*(check(row) for row in rows if row['next_poll']<=now))
        await self.refresh_awake()

    async def refresh_awake(self):
        async with self.awake_lock:
            now = self.store.clock()
            active = any(r['state']=='watching' and r['expires_at']>now for r in self.store.rows())
            if self.keep_awake and (active or self.awake_owned) and (now>=self.next_awake or not active):
                self.next_awake = now+60
                # The remote may accept a request even when its reply is lost.
                if active:self.awake_owned = True
                try:
                    await asyncio.wait_for(self.desktop.monitor_keep_awake(self.lease_id,active),8)
                    self.awake_owned = active
                except Exception as exc:
                    self.audit('desktop_watch_awake_error',type(exc).__name__)

    async def awake_loop(self):
        while True:
            try:
                await self.refresh_awake()
            except Exception as exc:
                self.audit('desktop_watch_awake_loop_error',type(exc).__name__)
            await asyncio.sleep(self.renewal_interval)

    async def run(self):
        renewal = asyncio.create_task(self.awake_loop())
        try:
            while True:
                try:
                    await self.tick()
                except Exception as exc:
                    self.audit('desktop_watch_service_error',type(exc).__name__)
                await asyncio.sleep(5)
        finally:
            renewal.cancel()
            await asyncio.gather(renewal,return_exceptions=True)
            if self.keep_awake and self.awake_owned:
                try:
                    await asyncio.wait_for(self.desktop.monitor_keep_awake(self.lease_id,False),8)
                except Exception:
                    pass
