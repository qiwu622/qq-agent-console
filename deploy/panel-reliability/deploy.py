"""Server-side additive deployment. No DB restore, QQ replay, or container restart.

Usage: python3 deploy.py STAGE [--plan] | --rollback BACKUP
The bundle supplies reviewed source hashes and current production preconditions.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path('/opt/qq-agent-admin')
STATIC = Path('/var/www/qq-agent-admin')
DATA = Path('/root/data/plugin_data/astrbot_plugin_codex_qq_bridge')
PLUGIN = Path('/root/data/plugins/astrbot_plugin_codex_qq_bridge')
CONFIG = Path('/etc/qq-agent-admin/config.json')
RELAY = Path('/etc/qq-provider-relay/config.json')
INCLUDE = Path('/etc/nginx/snippets/qq-agent-admin.conf')
NATIVE_DROPIN = Path('/etc/systemd/system/qq-agent-native.service.d/90-panel-release.conf')
CODEX = {'admin': Path('/root/.codex/qq-opencode/config.toml'),
         'public': Path('/home/qqcodex/.codex/qq-opencode/config.toml')}
UNITS = ('qq-provider-relay.service', 'qq-gateway-watchdog.service', 'qq-gateway-watchdog.timer')
LEASE = DATA/'admin-panel/deployment-lease.json'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic(path, content, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = path.stat() if path.exists() else None
    temporary = path.with_name(path.name + '.next')
    temporary.write_bytes(content)
    temporary.chmod(mode)
    if previous:
        os.chown(temporary, previous.st_uid, previous.st_gid)
    os.replace(temporary, path)


def link(path, target):
    temporary = path.with_name(path.name + '.next')
    if temporary.is_symlink():
        temporary.unlink()
    assert not temporary.exists()
    temporary.symlink_to(target)
    os.replace(temporary, path)


def run(*args):
    subprocess.run(args, check=True, timeout=45, stdout=subprocess.DEVNULL)


def inactive(include_queued=False):
    with sqlite3.connect(DATA / 'bridge.db') as db:
        assert db.execute('SELECT count(*) FROM context_tokens WHERE expires_at>?', (time.time(),)).fetchone()[0] == 0, 'Active QQ tokens; wait for completion'
        statuses = ('running', 'queued', 'recovering') if include_queued else ('running', 'recovering')
        assert db.execute('SELECT count(*) FROM tracked_tasks WHERE status IN ('+','.join('?' for _ in statuses)+')', statuses).fetchone()[0] == 0, 'Active QQ tasks; wait for completion'
    native_config = json.loads(Path('/etc/qq-agent-native/config.json').read_text())
    jobs = Path(native_config['jobsDir']) / 'jobs.db'
    if jobs.exists():
        with sqlite3.connect(jobs) as db:
            assert db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0] == 0, 'Native job active'


def request(url, payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json', **(headers or {})})
    with urllib.request.urlopen(req, timeout=40) as response:
        return json.load(response)


def hot_reload():
    config = json.loads(Path('/root/data/cmd_config.json').read_text())['dashboard']
    encode = lambda value: base64.urlsafe_b64encode(value).rstrip(b'=')
    head = encode(b'{"alg":"HS256","typ":"JWT"}')
    body = encode(json.dumps({'username': config['username'], 'exp': int(time.time())+120}).encode())
    raw = head + b'.' + body
    token = (raw + b'.' + encode(hmac.new(config['jwt_secret'].encode(), raw, hashlib.sha256).digest())).decode()
    result = request('http://172.21.0.2:6185/api/v1/plugins/astrbot_plugin_codex_qq_bridge/reload', {}, {'Authorization': 'Bearer '+token})
    assert result.get('status') == 'ok', 'Plugin hot reload failed; no container restart attempted'


def ready(url, headers=None, expected=None):
    for _ in range(20):
        try:
            value = request(url, headers=headers)
            if expected is None or value.get('status') == expected:
                return
        except urllib.error.HTTPError as error:
            if expected == 401 and error.code == 401:
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError('Service readiness not confirmed: '+url)


def saved(state, backup, path):
    key = str(path)
    if key in state['files']:
        return
    if path.exists():
        name = 'file-'+str(len(state['files']))
        shutil.copy2(path, backup / name)
        stat = path.stat()
        state['files'][key] = {'backup': name, 'mode': stat.st_mode & 0o777, 'uid': stat.st_uid, 'gid': stat.st_gid}
    else:
        state['files'][key] = None


def rollback(backup, guard=True):
    # Standalone rollback must also pause new dispatch before checking idle.
    # Failure rollback adopts this deployment's existing lease.
    if LEASE.exists():
        assert not guard, 'Another maintenance lease is active'
        owner = json.loads(LEASE.read_text())['owner']
    else:
        owner = secrets.token_hex(16)
        issued = time.time()
        atomic(LEASE, json.dumps({'owner': owner, 'issuedAt': issued, 'expiresAt': issued+600}).encode())
    try:
        return _rollback_locked(backup, guard)
    finally:
        if LEASE.exists() and json.loads(LEASE.read_text()).get('owner') == owner:
            LEASE.unlink()


def _rollback_locked(backup, guard=True):
    backup = backup.resolve()
    assert backup.parent == Path('/root/data/backups') and backup.name.startswith('qq-panel-reliability-')
    state = json.loads((backup/'rollback.json').read_text())
    inactive()
    if guard:
        for name, sha in state.get('after', {}).items():
            assert digest(Path(name)) == sha, 'Changed after deployment: '+name
    # Keep every task, message, operation receipt and route. Restore selections
    # through new versions; copying an old database could replay old work.
    sys.path.insert(0, state['release'])
    from infra.admin_panel.state import PanelState
    panel = PanelState(str(DATA/'admin-panel'), str(DATA/'bridge.db'))
    for profile in state['profiles']:
        current = panel.get('profile', profile['id'])
        if guard:
            assert current['version'] == state['profileVersions'][profile['id']], 'Profile changed; reconcile before rollback'
    for unit in ('qq-gateway-watchdog.timer', 'qq-gateway-watchdog.service', 'qq-provider-relay', 'qq-agent-admin', 'qq-agent-native'):
        # New units may not yet exist when the first installation fails. Their
        # absence must never prevent restarting the previous working services.
        subprocess.run(['systemctl', 'stop', unit], timeout=30, capture_output=True)
    for unit in UNITS:
        if state['files'].get('/etc/systemd/system/'+unit) is None:
            subprocess.run(['systemctl', 'disable', unit], timeout=15, capture_output=True)
    for profile in state['profiles']:
        current = panel.get('profile', profile['id'])
        panel.put('profile', profile['id'], profile, expected=current['version'])
    for name, record in state['files'].items():
        path = Path(name)
        if path == LEASE:
            continue  # Release only after services and the previous plugin are restored.
        if record:
            atomic(path, (backup/record['backup']).read_bytes(), record['mode'])
            os.chown(path, record['uid'], record['gid'])
        elif path.exists():
            path.unlink()
    for name, target in state['links'].items():
        link(Path(name), target)
    with sqlite3.connect(DATA/'bridge.db') as db:
        # A live Codex process retains its old endpoint. Detach idle bindings so
        # the next request creates a process using the restored configuration.
        db.execute("UPDATE chats SET admin_session_id='',public_session_id=''")
    run('systemctl', 'daemon-reload')
    run('systemctl', 'start', 'qq-agent-admin', 'qq-agent-native')
    hot_reload()
    run('nginx', '-t'); run('systemctl', 'reload', 'nginx')
    print(json.dumps({'rolledBack': str(backup), 'taskRecords': 'preserved', 'replayed': False}), flush=True)


def deploy(stage, plan=False):
    stage = stage.resolve()
    assert stage.parent == Path('/root/data/tmp') and stage.name.startswith('qq-panel-reliability-')
    manifest = json.loads((stage/'manifest.json').read_text())
    name = manifest['release']
    assert re.fullmatch(r'qq-panel-reliability-\d{8}-\d{6}', name)
    for path, sha in manifest['expected'].items():
        assert digest(Path(path)) == sha, 'Production changed: '+path
    for name_in_bundle, sha in manifest['files'].items():
        path = (stage/name_in_bundle).resolve()
        assert path.is_relative_to(stage) and not path.is_symlink()
        assert digest(path) == sha, 'Bundle changed: '+name_in_bundle
    inactive(include_queued=True)
    if plan:
        print(json.dumps({'preflight': 'PASS', 'files': len(manifest['files']), 'release': name, 'activeTasks': 0})); return
    release = ROOT/'releases'/name
    static = STATIC/'releases'/name
    backup = Path('/root/data/backups')/name
    assert not release.exists() and not static.exists() and not backup.exists()
    backup.mkdir(mode=0o700)
    config = json.loads(CONFIG.read_text())
    state = dict(files={}, links={str(ROOT/'current'): str((ROOT/'current').resolve()), str(STATIC/'current'): str((STATIC/'current').resolve())}, release=str(release), profiles=[], after={})
    paths = [CONFIG, RELAY, INCLUDE, NATIVE_DROPIN, LEASE, DATA/'admin-panel/health-connection.json', DATA/'admin-panel/runtime-profiles.json', *CODEX.values()]
    paths += [Path('/etc/systemd/system')/unit for unit in UNITS]
    paths += [PLUGIN/Path(n).name for n in manifest['files'] if n.startswith('plugin/')]
    for path in paths:
        saved(state, backup, path)
    for db_name, path in [('bridge.db', DATA/'bridge.db'), ('panel.db', DATA/'admin-panel/panel.db')]:
        with sqlite3.connect(path) as source, sqlite3.connect(backup/db_name) as target:
            source.backup(target)
    release.mkdir(parents=True)
    for relative in manifest['files']:
        if relative.startswith('infra/'):
            target = release/relative
        elif relative.startswith('dist/'):
            target = static/'qq-admin'/relative.removeprefix('dist/')
        else:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stage/relative, target)
    sys.path.insert(0, str(release))
    from infra.admin_panel.state import PanelState
    from infra.admin_panel.model_validation import fingerprint
    panel = PanelState(config['stateDir'], config['bridgeDb'])
    state['profiles'] = panel.list('profile')
    atomic(backup/'rollback.json', json.dumps(state).encode())
    try:
        # Install the drain-aware plugin before crossing any model configuration
        # boundary. Initial installation checks idle again immediately before
        # hot reload; later deployments can acquire this already-live lease.
        owner = secrets.token_hex(16)
        issued = time.time()
        atomic(LEASE, json.dumps({'owner': owner, 'issuedAt': issued, 'expiresAt': issued+600}).encode())
        inactive(include_queued=True)
        for relative in manifest['files']:
            if relative.startswith('plugin/'):
                atomic(PLUGIN/Path(relative).name, (stage/relative).read_bytes(), 0o644)
        atomic(DATA/'admin-panel/health-connection.json', json.dumps({'token': secrets.token_urlsafe(40), 'platformId': '小鸟游六花1'}).encode())
        inactive(include_queued=True)
        hot_reload()
        inactive()
        relay = dict(stateDir=config['stateDir'], bridgeDb=config['bridgeDb'], host='172.21.0.1', port=6196,
                     scopeTokens={s: secrets.token_urlsafe(40) for s in ('admin','public')}, legacyRoutes={})
        for profile in state['profiles']:
            assert profile['harnessId'] == 'codex', 'Deployment expects existing Codex defaults'
            route = panel.create_route(profile['scope'], panel.get('provider', profile['providerId']), profile['modelId'], fingerprint(panel, profile))
            relay['legacyRoutes'][profile['scope']] = route
            panel.put('profile', profile['id'], {**profile, 'runtimeModelId': route}, expected=profile['version'])
        state['profileVersions'] = {p['id']: p['version'] for p in panel.list('profile')}
        atomic(backup/'rollback.json', json.dumps(state).encode())
        atomic(RELAY, json.dumps(relay).encode())
        for unit in UNITS:
            atomic(Path('/etc/systemd/system')/unit, (stage/'infra'/unit).read_bytes(), 0o644)
        link(ROOT/'current', release)
        run('systemctl', 'daemon-reload'); run('systemctl', 'enable', '--now', 'qq-provider-relay')
        for scope in ('admin', 'public'):
            ready('http://172.21.0.1:6196/health', {'Authorization': 'Bearer '+relay['scopeTokens'][scope]}, 'ready')
        # Legacy literal defaults work during this cross-process transition.
        for scope, path in CODEX.items():
            raw = path.read_text()
            section = re.search(r'(?ms)^\[model_providers\.qq_opencode\]\s*\n(.*?)(?=^\[|\Z)', raw)
            assert section, 'Dedicated QQ provider section absent'
            value = section.group(1)
            value, count = re.subn(r'^base_url\s*=.*$', 'base_url = "http://172.21.0.1:6196/v1"', value, flags=re.M); assert count == 1
            value, count = re.subn(r'^experimental_bearer_token\s*=.*$', 'experimental_bearer_token = '+json.dumps(relay['scopeTokens'][scope]), value, flags=re.M); assert count == 1
            raw = raw[:section.start(1)] + value + raw[section.end(1):]
            atomic(path, raw.encode(), path.stat().st_mode & 0o777)
        inactive()
        config.update(providerRelayEnabled=True, release=name, buildTime=manifest['buildTime'])
        config['health'] = dict(napcatConfig='/root/Napcat/opt/QQ/resources/app/app_launcher/napcat/config/webui.json',
                                napcatUrl='http://127.0.0.1:6099', expectedAccount='3492290133',
                                qrPath='/root/Napcat/opt/QQ/resources/app/app_launcher/napcat/cache/qrcode.png',
                                bridgeUrl='http://172.21.0.2:6190', gatewayWatchdogEnabled=True, gatewayUnit='nc_3492290133.service')
        atomic(CONFIG, json.dumps(config, ensure_ascii=False).encode())
        atomic(NATIVE_DROPIN, b'[Service]\nWorkingDirectory=/opt/qq-agent-admin/current\nEnvironment=PYTHONPATH=/opt/qq-agent-admin/deps:/opt/qq-agent-admin/current\n', 0o644)
        run('systemctl', 'daemon-reload'); run('systemctl', 'restart', 'qq-agent-admin', 'qq-agent-native')
        ready('http://127.0.0.1:6193/admin/api/v1/bootstrap', expected=401)
        html = (stage/'dist/index.html').read_text()
        hashes = ' '.join("'sha256-"+base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()+"'" for script in re.findall(r'<script>(.*?)</script>', html, re.S))
        include = re.sub(r"script-src 'self'(?: 'sha256-[^']*')*;", "script-src 'self' "+hashes+';', INCLUDE.read_text())
        assert 'proxy_pass http://127.0.0.1:6193' in include
        atomic(INCLUDE, include.encode(), 0o644)
        link(STATIC/'current', static)
        run('nginx', '-t'); run('systemctl', 'reload', 'nginx')
        run('systemctl', 'enable', '--now', 'qq-gateway-watchdog.timer')
        assert json.loads(LEASE.read_text())['owner'] == owner, 'Deployment lease ownership changed'
        LEASE.unlink()
        state['after'] = {str(p): digest(p) for p in paths if p.exists()}
        atomic(backup/'rollback.json', json.dumps(state).encode())
        print(json.dumps({'deployed': name, 'backup': str(backup), 'QQReplay': False, 'containerRestart': False}), flush=True)
    except Exception:
        print('Deployment failed; attempting guarded idle rollback', flush=True)
        rollback(backup, guard=False)
        raise


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--rollback':
        rollback(Path(sys.argv[2]))
    else:
        deploy(Path(sys.argv[1]), '--plan' in sys.argv[2:])
