"""Calendar-driven QQ timetables. Runtime configuration is never model output.

A durable delivery intent precedes every send. Missing acknowledgements are
reconciled against QQ history, never retried as new external operations.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

TZ = timezone(timedelta(hours=8), 'Asia/Shanghai')


def validate_job(job):
    if not isinstance(job, dict) or not isinstance(job.get('id'),str) or not job['id'].strip():
        raise ValueError('课表缺少任务编号')
    if type(job.get('enabled',False)) is not bool:
        raise ValueError('课表启用状态必须是布尔值')
    if not isinstance(job.get('umo'),str):
        raise ValueError('课表发送目标无效')
    platform, kind, peer = job['umo'].split(':', 2)
    if not platform or kind not in ('GroupMessage', 'FriendMessage') or not peer.isdigit():
        raise ValueError('课表发送目标无效')
    start, end = date.fromisoformat(job['start_date']), date.fromisoformat(job['end_date'])
    if start.weekday() != 0 or end < start:
        raise ValueError('学期起始日必须是第一周周一')
    if not re.fullmatch(r'\d{2}:\d{2}', job.get('time', '07:00')):
        raise ValueError('课表时间必须是 HH:MM')
    hour, minute = map(int, job.get('time', '07:00').split(':'))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError('课表时间无效')
    if not isinstance(job.get('overrides',{}),dict) or not isinstance(job.get('courses'),list):
        raise ValueError('课表课程或调课配置格式无效')
    if job.get('review_from_week') is not None and (type(job['review_from_week']) is not int or not 1<=job['review_from_week']<=53):
        raise ValueError('待核对课程周次无效')
    for day, weekday in job.get('overrides', {}).items():
        date.fromisoformat(day)
        if weekday is not None and (type(weekday) is not int or not 0 <= weekday <= 6):
            raise ValueError('调课星期无效')
    for course in job['courses']:
        if not isinstance(course,dict):
            raise ValueError('课程格式无效')
        if type(course['weekday']) is not int or not 0 <= course['weekday'] <= 6:
            raise ValueError('课程星期无效')
        if not course['weeks'] or any(type(w) is not int or not 1 <= w <= 53 for w in course['weeks']):
            raise ValueError('课程周次无效')
        if not all(isinstance(course.get(k), str) and course[k].strip() for k in ('name', 'period', 'location')):
            raise ValueError('课程缺少名称、节次或地点')


def valid_message_receipt(value):
    return type(value) in (str,int) and str(value).strip() not in ('','0')


def render_timetable(job, day):
    validate_job(job)
    if not job.get('enabled', False):
        return None
    start, end = date.fromisoformat(job['start_date']), date.fromisoformat(job['end_date'])
    if not start <= day <= end:
        return None
    overrides = job.get('overrides', {})
    weekday = overrides.get(day.isoformat(), day.weekday() if day.weekday() < 5 else None)
    if weekday is None:
        return None
    week = (day - start).days // 7 + 1
    adjustment = f'，调课按周{"一二三四五六日"[weekday]}' if weekday != day.weekday() else ''
    lines = [f'{day.isoformat()} 周{"一二三四五六日"[day.weekday()]}｜第{week}周{adjustment}']
    courses = [c for c in job['courses'] if c['weekday'] == weekday and week in c['weeks']]
    lines.extend(f'{c["period"]}节 {c["name"]}｜{c["location"]}' for c in courses)
    if not courses:
        lines.append('已录入的课表今天没有课程。')
    if job.get('review_from_week') and week >= job['review_from_week']:
        lines.append('形势与政策的具体开课周次待核对，以上课表暂不包含该课，请查看教务通知。')
    return '\n'.join(lines)


class TimetableScheduler:
    def __init__(self, db_path, config_path, send, lookup, audit=None, prepare=None):
        self.db_path, self.config_path = str(db_path), Path(config_path)
        self.send, self.lookup, self.audit = send, lookup, audit or (lambda *a, **k: None)
        self.prepare = prepare
        self._lock = asyncio.Lock()
        with self._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS timetable_deliveries (
                schedule_id TEXT NOT NULL, day TEXT NOT NULL, umo TEXT NOT NULL,
                text TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
                PRIMARY KEY(schedule_id,day))''')
            # A crash may have occurred after the platform accepted the send.
            db.execute("UPDATE timetable_deliveries SET status='uncertain', error='服务重启，发送回执待核对' WHERE status='sending'")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _record(self, job_id, day, status, receipt='', error=''):
        with self._db() as db:
            db.execute('UPDATE timetable_deliveries SET status=?,receipt=?,error=?,updated_at=? WHERE schedule_id=? AND day=?',
                       (status, str(receipt), error, time.time(), job_id, day))

    def _configuration(self):
        if not self.config_path.exists():
            return []
        jobs = json.loads(self.config_path.read_text(encoding='utf-8'))
        if not isinstance(jobs, list):
            raise ValueError('课表配置必须是列表')
        counts = Counter(j.get('id') for j in jobs if isinstance(j,dict) and isinstance(j.get('id'),str))
        entries = []
        for index, job in enumerate(jobs):
            try:
                validate_job(job)
                if counts[job['id']] != 1:
                    raise ValueError('课表编号重复')
            except (ValueError,TypeError,KeyError):
                entries.append((index, job, False))
            else:
                entries.append((index, job, True))
        return entries

    def status_snapshot(self, now=None):
        """Read configuration and today's ledger without sending or reconciling."""
        now = (now or datetime.now(TZ)).astimezone(TZ)
        result = {'available': False, 'day': now.date().isoformat(), 'items': []}
        try:
            entries = self._configuration()
            with closing(sqlite3.connect(Path(self.db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
                db.row_factory = sqlite3.Row
                rows = {r['schedule_id']: r for r in db.execute(
                    'SELECT schedule_id,umo,status,receipt FROM timetable_deliveries WHERE day=?', (result['day'],))}
        except (OSError,ValueError,TypeError,sqlite3.Error):
            return result
        for index, job, valid in entries[:12]:
            item = {'index': index+1, 'todayStatus': 'invalid', 'receiptConfirmed': False}
            if valid:
                item['id'] = ' '.join(job['id'].split())[:80]
                item['time'] = job.get('time','07:00')
                previous = rows.get(job['id'])
                if previous:
                    if previous['umo'] != job['umo']:
                        status = 'target_changed'
                    elif previous['status']=='sent' and valid_message_receipt(previous['receipt']):
                        status = 'sent'
                        item['receiptConfirmed'] = True
                    elif previous['status']=='sending':
                        status = 'sending'
                    else:
                        status = 'uncertain'
                elif not job.get('enabled',False):
                    status = 'disabled'
                elif not render_timetable(job,now.date()):
                    status = 'not_scheduled'
                elif now.strftime('%H:%M') < item['time']:
                    status = 'upcoming'
                else:
                    status = 'pending'
                item['todayStatus'] = status
            result['items'].append(item)
        result.update(available=True,total=len(entries),hasMore=len(entries)>12)
        return result

    def status_text(self, *, running, now=None):
        snapshot = self.status_snapshot(now)
        lines = [f'课表状态｜{snapshot["day"]}（北京时间）',
                 '定时后台：运行中。' if running else '定时后台：未运行，等待恢复。']
        if not snapshot['available']:
            return '\n'.join(lines+['配置或发送记录暂不可读，今天是否送达尚未核实。'])
        labels = {
            'sent':'今天已确认送达', 'sending':'正在发送，尚无送达确认',
            'uncertain':'发送回执待核对，不自动补发',
            'target_changed':'今天记录属于旧发送目标，当前目标未确认，不自动补发',
            'disabled':'已停用', 'not_scheduled':'今天未安排发送',
            'upcoming':'还未到发送时间', 'pending':'已到时间，尚无发送记录，等待调度或连接恢复',
            'invalid':'配置无效，该项未调度',
        }
        for item in snapshot['items']:
            name = item.get('id',f'配置第 {item["index"]} 项')
            clock = f'（{item["time"]}）' if 'time' in item else ''
            lines.append(f'• {name}{clock}：{labels[item["todayStatus"]]}。')
        if not snapshot['items']:
            lines.append('尚未配置定时课表。')
        if snapshot['hasMore']:
            lines.append(f'共 {snapshot["total"]} 项，已显示前 12 项。')
        return '\n'.join(lines)

    async def tick(self, now=None):
        now = (now or datetime.now(TZ)).astimezone(TZ)
        if not self.config_path.exists():
            return
        async with self._lock:
            for index,job,valid in self._configuration():
                if not valid:
                    self.audit('timetable_invalid_job',f'index={index}; 该项配置未通过校验，未发送')
                    continue
                body = render_timetable(job, now.date())
                if not body or now.strftime('%H:%M') < job.get('time', '07:00').zfill(5):
                    continue
                day = now.date().isoformat()
                marker = hashlib.sha256(f'{job["id"]}:{day}'.encode()).hexdigest()[:10]
                text = body + f'\n[课表 {marker}]'
                with self._db() as db:
                    previous = db.execute('SELECT * FROM timetable_deliveries WHERE schedule_id=? AND day=?', (job['id'], day)).fetchone()
                if previous:
                    if previous['status'] == 'uncertain':
                        try:
                            receipt = await asyncio.wait_for(self.lookup(previous['umo'], previous['text']), 20)
                        except Exception:
                            receipt = None
                        if valid_message_receipt(receipt):
                            self._record(job['id'], day, 'sent', receipt)
                            self.audit('timetable_receipt_recovered', f'schedule={job["id"]} day={day}', umo=job['umo'])
                    continue
                if self.prepare:
                    try:
                        await asyncio.wait_for(self.prepare(job['umo']), 15)
                    except Exception:
                        # Nothing was sent. An offline platform can safely be
                        # checked again on the next calendar tick.
                        continue
                with self._db() as db:
                    claim = db.execute('INSERT OR IGNORE INTO timetable_deliveries(schedule_id,day,umo,text,status,updated_at) VALUES(?,?,?,?,?,?)',
                                       (job['id'], day, job['umo'], text, 'sending', time.time()))
                if not claim.rowcount:
                    continue
                try:
                    receipt = await asyncio.wait_for(self.send(job['umo'], text), 25)
                    if not valid_message_receipt(receipt):
                        raise RuntimeError('平台未返回消息编号')
                except asyncio.CancelledError:
                    self._record(job['id'], day, 'uncertain', error='服务停止，发送回执待核对')
                    raise
                except Exception as exc:
                    self._record(job['id'], day, 'uncertain', error=type(exc).__name__)
                    self.audit('timetable_delivery_uncertain', f'schedule={job["id"]} day={day} error={type(exc).__name__}', umo=job['umo'])
                else:
                    self._record(job['id'], day, 'sent', receipt)
                    self.audit('timetable_sent', f'schedule={job["id"]} day={day} receipt={receipt}', umo=job['umo'])

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as exc:
                self.audit('timetable_error', type(exc).__name__)
                await asyncio.sleep(240)
            await asyncio.sleep(30)


class OneBotTimetableTransport:
    def __init__(self, context):
        self.context = context

    def target(self, umo):
        platform_id, kind, peer = umo.split(':', 2)
        if kind not in ('GroupMessage', 'FriendMessage') or not peer.isdigit():
            raise ValueError('课表发送目标无效')
        platform = self.context.get_platform_inst(platform_id)
        if platform is None:
            raise RuntimeError('QQ 平台未连接')
        return platform.get_client().api, 'group' if kind == 'GroupMessage' else 'private', int(peer)

    async def prepare(self, umo):
        api, kind, peer = self.target(umo)
        await api.call_action('get_login_info')

    async def send(self, umo, text):
        api, kind, peer = self.target(umo)
        result = await api.call_action(f'send_{kind}_msg', **{'group_id' if kind == 'group' else 'user_id': peer},
                                       message=[{'type': 'text', 'data': {'text': text}}])
        receipt = result.get('message_id') if isinstance(result,dict) and result.get('retcode',0)==0 and result.get('status','ok') in ('ok','success') else None
        return receipt if valid_message_receipt(receipt) else None

    async def lookup(self, umo, text):
        api, kind, peer = self.target(umo)
        login = await api.call_action('get_login_info')
        result = await api.call_action(f'get_{kind}_msg_history', **{'group_id' if kind == 'group' else 'user_id': peer}, count=100)
        for message in result.get('messages', []):
            if str(message.get('user_id') or (message.get('sender') or {}).get('user_id')) != str(login['user_id']):
                continue
            parts = message.get('message', [])
            actual = ''.join(p.get('data', {}).get('text', '') for p in parts if p.get('type') == 'text') if isinstance(parts, list) else str(parts)
            if actual == text and valid_message_receipt(message.get('message_id')):
                return str(message['message_id'])
        return None
