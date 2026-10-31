"""Root-owned fixed checks and bounded repair; accepts no shell from a model."""
import json
import os
import shutil
import sqlite3
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .core import recovery_allowed


def save(path, value):
    path = Path(path)
    tmp = path.with_suffix('.next')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush(); os.fsync(stream.fileno())
    os.replace(tmp, path)


def task_upstream_checks(db, now):
    """Count recent transport failures, including requests blocked before completion."""
    checks = []
    for scope, mode in [('admin', 'server'), ('public', 'normal')]:
        rows = db.execute(
            "SELECT status,error FROM tracked_tasks WHERE mode=? AND updated_at>? "
            "AND status IN ('failed','blocked','completed') ORDER BY updated_at DESC LIMIT 10",
            (mode, now-300)).fetchall()
        failures = 0
        for status, error in rows:
            if status == 'completed':
                break
            if re.search(r'(?i)(429|50[234]|timeout|timed.out|connection|网络|连接|上游|限流)', error or ''):
                failures += 1
        checks.append({'id': 'task_upstream_'+scope, 'ok': failures < 3, 'scopes': [scope],
                       'detail': f'{scope} 最近五分钟连续上游失败 {failures} 次'})
    return checks


def session_admission_check(detail, now, scope):
    """A live runner heartbeat does not resolve an abandoned approval."""
    pending = (detail.get('agentState') or {}).get('requests') or {}
    stale = 0
    for request in pending.values():
        if request.get('status') in ('approved', 'denied', 'cancelled', 'completed'):
            continue
        created = request.get('createdAt')
        if not isinstance(created, (int, float)) or now-created/1000 >= 300:
            stale += 1
    # Approval is per conversation. Keep the incident visible, but let the
    # bridge enforce that conversation's admission rather than disabling every
    # chat in the same scope (which also prevents safe stale-binding recovery).
    return {'id': 'session_admission_'+scope, 'ok': stale == 0, 'scopes': [],
            'detail': (f'{scope} 有 {stale} 条审批滞留或时间未知；由桥接按会话隔离处理'
                       if stale else f'{scope} 未发现滞留审批')}


def bridge_session_checks(db, config_path, opener, now):
    """Read only currently bound sessions; never approve, abort or replay a task."""
    checks = []
    for scope, column, endpoint_key, token_key in [
        ('admin', 'admin_session_id', 'hapi_endpoint', 'access_token'),
        ('public', 'public_session_id', 'public_hapi_endpoint', 'public_access_token'),
    ]:
        try:
            # AstrBot rewrites its configuration with a UTF-8 BOM on reload.
            config = json.loads(Path(config_path).read_text(encoding='utf-8-sig'))
            # Column identifiers are fixed above, never supplied by a caller.
            sessions = db.execute(
                f'SELECT DISTINCT {column} FROM chats WHERE {column} IS NOT NULL '
                f"AND {column} != '' LIMIT 9").fetchall()
            if len(sessions) > 8:
                raise ValueError('Session probe bound exceeded')
            check = session_admission_check({}, now, scope)
            if sessions:
                endpoint = config[endpoint_key].rstrip('/')
                request = urllib.request.Request(endpoint+'/api/auth',
                    data=json.dumps({'accessToken': config[token_key]}).encode(),
                    headers={'Content-Type': 'application/json'})
                with opener.open(request, timeout=4) as response:
                    token = json.load(response)['token']
                for (sid,) in sessions:
                    from urllib.parse import quote
                    request = urllib.request.Request(endpoint+'/api/sessions/'+quote(sid, safe=''),
                        headers={'Authorization': 'Bearer '+token})
                    with opener.open(request, timeout=4) as response:
                        detail = json.load(response)['session']
                    check = session_admission_check(detail, now, scope)
                    if not check['ok']:
                        break
            checks.append(check)
        except Exception:
            # Do not disclose credentials, tool arguments or response bodies in notices.
            checks.append({'id': 'session_admission_'+scope, 'ok': False, 'scopes': [scope],
                           'detail': f'{scope} 执行会话状态检查失败'})
    return checks


def sample(config):
    import fcntl
    path = Path(config['state'])
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            state = {}
        now = time.time()
        mem = {line.split(':')[0]: int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines()}
        disk = shutil.disk_usage('/')
        out = {'name': config['name'], 'at': now, 'reachable': True,
               'available_mb': mem['MemAvailable']//1024, 'disk_percent': round(disk.used/disk.total*100, 1),
               'load_1m': os.getloadavg()[0], 'checks': [], 'issues': [], 'repairs': []}
        for item in config.get('units', []):
            unit = item['unit']
            if not unit.endswith('.service') or '/' in unit or any(c.isspace() for c in unit):
                raise ValueError('Invalid configured unit')
            status = subprocess.run(['systemctl', 'is-active', unit], capture_output=True, text=True, timeout=6).stdout.strip()
            history = state.get(unit, [])
            if recovery_allowed(history, state=status, now=now, allow=item.get('repair_failed', False)):
                state[unit] = [t for t in history if now-t < 21600] + [now]
                save(path, state)  # Commit intent before external action.
                result = subprocess.run(['systemctl', 'restart', '--no-block', unit], capture_output=True, timeout=8)
                out['repairs'].append({'id': unit, 'at': now, 'result':
                    '已请求重启，等待后续健康检查' if result.returncode == 0 else '重启请求失败'})
            ok = status == 'active'
            out['checks'].append({'id': unit, 'ok': ok, 'scopes': item.get('scopes', []),
                                  'detail': f'{unit} 状态 {status}'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for item in config.get('http', []):
            ok = False
            try:
                headers = {'Authorization': 'Bearer '+item['token']} if item.get('token') else {}
                with opener.open(urllib.request.Request(item['url'], headers=headers), timeout=4) as r:
                    data = r.read(128*1024)
                    ok = r.status == 200
                    if item.get('json_true'):
                        parsed = json.loads(data)
                        ok = ok and all(parsed.get(k) is True for k in item['json_true'])
            except Exception:
                pass
            out['checks'].append({'id': item['id'], 'ok': ok, 'scopes': item.get('scopes', []),
                                  'detail': item['id'] + (' 正常' if ok else ' 探测失败')})
        if config.get('task_db'):
            try:
                db = sqlite3.connect(Path(config['task_db']).as_uri()+'?mode=ro', uri=True, timeout=2)
                try:
                    out['checks'].extend(task_upstream_checks(db, now))
                    if config.get('bridge_config'):
                        out['checks'].extend(bridge_session_checks(db, config['bridge_config'], opener, now))
                finally:
                    db.close()
            except (OSError, sqlite3.Error):
                out['checks'].append({'id':'task_state', 'ok':False, 'scopes':[], 'detail':'任务状态只读检查暂不可用'})
        for kind, bad, detail in [('disk', out['disk_percent'] >= 90, '根分区占用达到 90%'),
                                 ('memory', out['available_mb'] < 100, '可用内存低于 100MB')]:
            out['checks'].append({'id': kind, 'ok': not bad, 'scopes': [],
                                  'detail': detail if bad else ('磁盘占用正常' if kind == 'disk' else '可用内存正常')})
        out['issues'] = [{'id': x['id'], 'detail': x['detail']} for x in out['checks'] if not x['ok']]
        save(path, state)
        return out


def main():
    config = json.loads(Path('/etc/qq-ops-guard/host.json').read_text())
    if '--remote' not in sys.argv:
        print(json.dumps(sample(config), ensure_ascii=False)); return
    # SSH authorized_keys forces this exact entrypoint; SSH_ORIGINAL_COMMAND ignored.
    data = json.loads(sys.stdin.buffer.read(256*1024))
    if data.get('op') == 'sample':
        print(json.dumps(sample(config), ensure_ascii=False))
    elif data.get('op') == 'publish' and config.get('snapshot'):
        snap = data['snapshot']
        if not isinstance(snap, dict) or abs(time.time()-float(snap.get('at', 0))) > 120:
            raise ValueError('Invalid or expired snapshot')
        if not isinstance(snap.get('hosts'), list) or not isinstance(snap.get('notifications'), list):
            raise ValueError('Invalid snapshot structure')
        save(config['snapshot'], snap)
        print('{"ok":true}')
    else:
        raise ValueError('Unsupported operation')


if __name__ == '__main__':
    main()
