"""Server-local reversible QQ cutover after live model/tool/image validation.

Keeps the machine-wide Codex configuration and the bot's original messages intact.
Never prints credentials or replays historical work. Run as root on this deployment.
"""
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib

BASE = Path('/root/data/plugin_data/astrbot_plugin_codex_qq_bridge')
CONFIG = Path('/etc/qq-agent-admin/config.json')
NGINX = Path('/etc/nginx/conf.d/qq-opencode-proxy.conf')
MODEL = 'mimo-v2.6-flash-free'
PROVIDER = 'opencode-zen-local'
DROPINS = [Path('/etc/systemd/system') / (unit + '.service.d') / 'opencode.conf'
           for unit in ('hapi-runner', 'hapi-runner-public')]
sys.path[:0] = ['/opt/qq-agent-admin/current', '/opt/qq-agent-admin/deps']
from infra.admin_panel.state import PanelState, now_iso


def run(*args):
    subprocess.run(args, check=True, capture_output=True)


def idle():
    with sqlite3.connect(BASE / 'bridge.db') as db:
        assert db.execute('SELECT count(*) FROM context_tokens WHERE expires_at>?', (time.time(),)).fetchone()[0] == 0, 'Active tool leases; wait for tasks to finish'
        assert db.execute("SELECT count(*) FROM tracked_tasks WHERE status IN ('running','queued','pending')").fetchone()[0] == 0, 'Active tasks; postpone cutover'
        assert db.execute("SELECT count(*) FROM conversation_inbox WHERE state IN ('pending','running','queued','received')").fetchone()[0] == 0, 'Unread accepted messages; postpone cutover'


def detach():
    with sqlite3.connect(BASE / 'bridge.db') as db:
        db.execute('UPDATE chats SET admin_session_id=NULL,public_session_id=NULL')


def rollback(folder):
    idle()
    run('docker', 'stop', '-t', '30', 'astrbot')
    try:
        manifest = json.loads((folder / 'manifest.json').read_text())
        for index, filename in enumerate(manifest['files']):
            path = Path(filename)
            source = folder / f'file-{index}'
            if source.exists():
                shutil.copy2(source, path)
            elif path in DROPINS:
                path.unlink(missing_ok=True)
        config = json.loads(CONFIG.read_text())
        state = PanelState(config['stateDir'], config['bridgeDb'])
        for profile in manifest['profiles']:
            state.put('profile', profile['id'], profile)
        for provider in state.list('provider'):
            state.put('provider', provider['id'], {**provider, 'isDefault': provider['id'] == config['nativeProviderId']})
        detach()
        run('systemctl', 'daemon-reload')
        run('nginx', '-t')
        run('systemctl', 'reload', 'nginx')
        run('systemctl', 'restart', 'hapi-runner', 'hapi-runner-public', 'qq-agent-admin')
    finally:
        run('docker', 'start', 'astrbot')
    print(json.dumps({'rolledBack': True, 'taskRecordsPreserved': True}))


def activate():
    idle()
    config = json.loads(CONFIG.read_text())
    assert config['nativeProviderId'] != PROVIDER, 'Already activated; inspect rather than repeat'
    state = PanelState(config['stateDir'], config['bridgeDb'])
    client = json.loads(Path('/etc/opencode-proxy/client.json').read_text())
    backup = Path('/root/data/backups') / time.strftime('qq-opencode-%Y%m%d-%H%M%S')
    backup.mkdir(mode=0o700)
    files = [CONFIG, NGINX, *DROPINS]
    for index, path in enumerate(files):
        if path.exists(): shutil.copy2(path, backup / f'file-{index}')
    manifest = {'files': list(map(str, files)), 'profiles': state.list('profile')}
    (backup / 'manifest.json').write_text(json.dumps(manifest))
    for source in [BASE / 'bridge.db', BASE / 'admin-panel' / 'panel.db']:
        with sqlite3.connect(source) as src, sqlite3.connect(backup / source.name) as dest: src.backup(dest)
    homes = []
    for user, oldhome, newhome in [
        ('root', '/root/.codex', '/root/.codex/qq-opencode'),
        ('qqcodex', '/home/qqcodex/.codex', '/home/qqcodex/.codex/qq-opencode'),
    ]:
        old, new = Path(oldhome), Path(newhome)
        assert not new.exists(), 'Staged home already exists; inspect before proceeding'
        account = pwd.getpwnam(user)
        new.mkdir(mode=0o700)
        source = (old / 'config.toml').read_text()
        if re.search(r'^web_search\s*=', source, re.M):
            source = re.sub(r'^web_search\s*=.*$', 'web_search = "live"', source, count=1, flags=re.M)
        else:
            source = 'web_search = "live"\n' + source
        for key, value in [('model_provider', 'qq_opencode'), ('model', MODEL), ('model_reasoning_effort', 'low')]:
            source, count = re.subn(r'^' + key + r'\s*=.*$', key + ' = ' + json.dumps(value), source, count=1, flags=re.M)
            assert count == 1, 'Missing top-level Codex setting: ' + key
        source += '\n[model_providers.qq_opencode]\nname = "OpenCode Zen local"\nwire_api = "responses"\nrequires_openai_auth = false\n'
        source += 'base_url = ' + json.dumps(client['baseUrl']) + '\nexperimental_bearer_token = ' + json.dumps(client['token']) + '\n'
        parsed = tomllib.loads(source)
        assert parsed['model_provider'] == 'qq_opencode'
        (new / 'config.toml').write_text(source)
        (new / 'config.toml').chmod(0o600)
        os.chown(new, account.pw_uid, account.pw_gid)
        os.chown(new / 'config.toml', account.pw_uid, account.pw_gid)
        if (old / 'skills').exists(): (new / 'skills').symlink_to(old / 'skills', target_is_directory=True)
        homes.append(str(new))
    # Admission is paused only for the small atomic switch, after the drain check.
    idle()
    run('docker', 'stop', '-t', '30', 'astrbot')
    try:
        idle()
        text = NGINX.read_text()
        location = '''    location = /v1/responses {
        proxy_pass http://127.0.0.1:8790;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Authorization "";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 360s;
    }
'''
        if 'location = /v1/responses' not in text:
            NGINX.write_text(text.replace('    location / {', location + '    location / {'))
        run('nginx', '-t')
        for path, home in zip(DROPINS, homes):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('[Service]\nEnvironment=CODEX_HOME=' + home + '\n')
        for old in state.list('provider'):
            if old.get('isDefault'): state.put('provider', old['id'], {**old, 'isDefault': False})
        state.put('provider', PROVIDER, dict(label='OpenCode Zen（服务器代理）', protocol='openai_compatible', baseUrl=client['baseUrl'],
            websiteUrl='https://opencode.ai/zen', credentialRef='vault:' + PROVIDER, credentialStatus='valid',
            discoveredModelsCount=8, isDefault=True, trustedLocalEndpoint=True, createdAt=now_iso(), lastTestTime=now_iso()), secret=client['token'])
        for profile in manifest['profiles']:
            if profile['scope'] in ('admin', 'public'):
                state.put('profile', profile['id'], {**profile, 'providerId': PROVIDER, 'modelId': MODEL, 'harnessId': 'codex',
                    'enableReasoning': True, 'reasoningEffort': 'low', 'applicationStatus': 'future_only'})
        config['nativeProviderId'] = PROVIDER
        CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2))
        detach()
        run('systemctl', 'daemon-reload')
        run('systemctl', 'reload', 'nginx')
        run('systemctl', 'restart', 'hapi-runner', 'hapi-runner-public', 'qq-agent-admin')
        state.audit('deployment', 'activate-opencode', PROVIDER)
    finally:
        run('docker', 'start', 'astrbot')
    print(json.dumps({'activated': True, 'model': MODEL, 'baseUrl': client['baseUrl'], 'backup': str(backup), 'oldCodexConfigPreserved': True, 'historyReplayed': False}))


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--rollback': rollback(Path(sys.argv[2]))
    elif len(sys.argv) == 2 and sys.argv[1] == '--activate': activate()
    else: raise SystemExit('Use --activate or --rollback BACKUP_PATH')
