"""Independent cross-host probes; stateful incident deduplication and recovery."""
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

from .core import circuit
from .host_agent import sample, save


def remote(config, payload):
    cmd = ['ssh', '-i', config['key'], '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
           '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile='+config['known_hosts'],
           '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2', config['target']]
    p = subprocess.run(cmd, input=json.dumps(payload), text=True, capture_output=True, timeout=65)
    if p.returncode:
        raise RuntimeError('Remote probe unavailable')
    return json.loads(p.stdout)


def build_snapshot(state, hosts, now):
    state.setdefault('checks', {})
    notices = [x for x in state.get('notifications', []) if now - x['at'] < 86400][-100:]
    snap = {'at': now, 'hosts': hosts, 'incidents': [], 'primary_down': {'admin': False, 'public': False}}
    for host in hosts:
        checks = host.get('checks', []) if host['reachable'] else [
            {'id': 'connection', 'ok': False, 'scopes': [], 'detail': host['name']+' 巡检连接中断，主机状态未确认'}]
        # A successful connection clears the distinct transport incident.
        if host['reachable']:
            checks = checks + [{'id': 'connection', 'ok': True, 'scopes': [], 'detail': host['name']+' 巡检连接恢复'}]
        for check in checks:
            key = host['name'] + ':' + check['id']
            old = state['checks'].get(key, {})
            current = circuit(old, check['ok'], now)
            current['detail'] = check['detail']
            current['scopes'] = check.get('scopes', [])
            if current['down'] != old.get('down', False):
                text = ('【运维告警】' if current['down'] else '【运维恢复】') + host['name']+' / '+check['detail']
                if current['down']:
                    text += '。已连续三次确认异常；仅对预先允许且失败的服务尝试恢复，不重复执行聊天任务。'
                else:
                    text += '。连续三次检查通过。'
                notices.append({'id': key+':'+str(now), 'at': now, 'text': text})
            state['checks'][key] = current
        for repair in host.get('repairs', []):
            notices.append({'id': host['name']+':repair:'+repair['id']+':'+str(repair['at']),
                            'at': now, 'text': '【运维修复】'+host['name']+' / '+repair['id']+'：'+repair['result']})
    # Retain outages until positive recovery, including when host checks disappear.
    for key, check in state['checks'].items():
        if check.get('down'):
            snap['incidents'].append({'id': key, 'detail': check['detail']})
            for scope in check.get('scopes', []):
                snap['primary_down'][scope] = True
    state['notifications'] = notices[-100:]
    snap['notifications'] = state['notifications']
    return snap


def main():
    import fcntl
    config = json.loads(Path('/etc/qq-ops-guard/monitor.json').read_text())
    path = Path(config['state'])
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            state = {}
        hosts = [sample(json.loads(Path('/etc/qq-ops-guard/host.json').read_text()))]
        if config.get('remote'):
            try:
                hosts.append(remote(config['remote'], {'op':'sample'}))
            except Exception:
                hosts.append({'name': config['remote']['name'], 'reachable': False})
        snap = build_snapshot(state, hosts, time.time())
        save(path, state)
        save(config['snapshot'], snap)
        if config.get('remote'):
            try:
                remote(config['remote'], {'op': 'publish', 'snapshot': snap})
                print(json.dumps({'hosts': len(hosts), 'incidents': len(snap['incidents']), 'published': True}))
            except Exception:
                print(json.dumps({'hosts': len(hosts), 'incidents': len(snap['incidents']), 'published': False}))


if __name__ == '__main__':
    main()
