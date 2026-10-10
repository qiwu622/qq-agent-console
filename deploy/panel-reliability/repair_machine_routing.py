"""Apply a reviewed relay-machine patch while durable QQ ingress is paused.

Run on the existing deployment: python3 repair_machine_routing.py STAGE
STAGE/manifest.json lists source targets, expected hashes and new source hashes.
No failed tasks are replayed and no QQ messages are sent by this installer.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import shutil
import sys
import time


def install(stage):
    stage = Path(stage).resolve()
    assert stage.parent == Path('/root/data/tmp') and stage.name.startswith('qq-relay-machines-')
    manifest = json.loads((stage/'manifest.json').read_text())
    spec = importlib.util.spec_from_file_location('previous_deployment', manifest['deploymentHelper'])
    helper = importlib.util.module_from_spec(spec); spec.loader.exec_module(helper)
    assert not helper.LEASE.exists(), 'Another maintenance operation is active'
    for item in manifest['files']:
        source = stage/item['source']; target = Path(item['target'])
        assert source.resolve().is_relative_to(stage)
        assert target.is_relative_to(helper.PLUGIN) or target.is_relative_to(helper.ROOT/'current')
        assert hashlib.sha256(source.read_bytes()).hexdigest() == item['sha256']
        assert helper.digest(target) == item['expected'], 'Production source changed: '+str(target)
    backup = Path('/root/data/backups')/stage.name
    backup.mkdir(mode=0o700)
    paths = [Path(i['target']) for i in manifest['files']] + [helper.CONFIG, helper.DATA/'admin-panel/runtime-profiles.json']
    records = []
    for index, path in enumerate(paths):
        saved = backup/str(index); shutil.copy2(path, saved)
        records.append({'path': str(path), 'saved': str(saved), 'mode': path.stat().st_mode & 0o777})
    helper.atomic(backup/'files.json', json.dumps(records).encode())
    owner, issued = secrets.token_hex(16), time.time()
    helper.atomic(helper.LEASE, json.dumps({'owner': owner, 'issuedAt': issued, 'expiresAt': issued+300}).encode())
    changed = False
    try:
        helper.inactive()
        config = json.loads(helper.CONFIG.read_text())
        assert config.get('providerRelayEnabled') is True
        changed = True
        for item in manifest['files']:
            helper.atomic(Path(item['target']), (stage/item['source']).read_bytes(), 0o644)
        config['providerRelayMachines'] = {'admin': ['server-admin'], 'public': ['qq-public']}
        helper.atomic(helper.CONFIG, json.dumps(config, ensure_ascii=False).encode())
        helper.run('systemctl', 'restart', 'qq-agent-admin')
        helper.ready('http://127.0.0.1:6193/admin/api/v1/bootstrap', expected=401)
        policy = json.loads((helper.DATA/'admin-panel/runtime-profiles.json').read_text())
        assert policy['providerRelayMachines'] == config['providerRelayMachines']
        helper.hot_reload()
        result = {str(Path(i['target'])): helper.digest(Path(i['target'])) for i in manifest['files']}
        helper.atomic(backup/'applied.json', json.dumps(result).encode())
        print(json.dumps({'status': 'PASS', 'backup': str(backup), 'publicMachine': 'qq-public', 'failedTaskReplay': False}), flush=True)
    except Exception:
        if changed:
            for record in records:
                helper.atomic(Path(record['path']), Path(record['saved']).read_bytes(), record['mode'])
            helper.run('systemctl', 'restart', 'qq-agent-admin')
            helper.hot_reload()
        raise
    finally:
        if helper.LEASE.exists() and json.loads(helper.LEASE.read_text()).get('owner') == owner:
            helper.LEASE.unlink()


if __name__ == '__main__': install(sys.argv[1])
