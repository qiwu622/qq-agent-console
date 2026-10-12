"""Update an existing panel's static files without changing nginx or the API.

Run on the deployment host: python3 update_admin_static.py STAGING_DIRECTORY
Rollback: python3 update_admin_static.py --rollback BACKUP_DIRECTORY
The manifest pins the current release and nginx include before switching.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

ROOT = Path('/var/www/qq-agent-admin')
CURRENT = ROOT / 'current'
INCLUDE = Path('/etc/nginx/snippets/qq-agent-admin.conf')
BACKUPS = Path('/root/data/backups')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def link(release):
    assert release.is_dir() and release.parent == ROOT / 'releases'
    temporary = ROOT / '.static-next'
    assert not temporary.exists() and not temporary.is_symlink()
    try:
        temporary.symlink_to(release)
        os.replace(temporary, CURRENT)
    finally:
        if temporary.is_symlink():
            temporary.unlink()


def served(relative):
    return subprocess.run([
        'curl', '--fail', '--silent', '--show-error', '--max-time', '15',
        '--resolve', 'www.qiwu.asia:8443:127.0.0.1',
        'https://www.qiwu.asia:8443/qq-admin/' + relative,
    ], check=True, capture_output=True).stdout


def rollback(backup):
    backup = backup.resolve()
    assert backup.parent == BACKUPS and backup.name.startswith('qq-admin-static-')
    state = json.loads((backup / 'rollback.json').read_text())
    assert CURRENT.is_symlink() and str(CURRENT.resolve()) == state['release'], 'Release changed; reconcile first'
    assert digest(INCLUDE) == state['nginxSha256'], 'Nginx changed; reconcile first'
    link(Path(state['previousRelease']))
    assert served('index.html') == (CURRENT / 'qq-admin/index.html').read_bytes()
    print(json.dumps({'rolledBack': str(backup), 'release': str(CURRENT.resolve())}), flush=True)


def deploy(stage):
    stage = stage.resolve()
    assert stage.parent == Path('/root/data/tmp')
    manifest = json.loads((stage / 'manifest.json').read_text())
    name = manifest['release']
    assert re.fullmatch(r'qq-admin-static-\d{8}-\d{6}', name) and stage.name == name
    assert CURRENT.is_symlink() and CURRENT.resolve().parent == ROOT / 'releases'
    previous = CURRENT.resolve()
    assert str(previous) == manifest['previousRelease'], 'Release changed; reconcile first'
    assert digest(INCLUDE) == manifest['nginxSha256'], 'Nginx changed; reconcile first'
    release = ROOT / 'releases' / name
    backup = BACKUPS / name
    assert not release.exists() and not backup.exists(), 'Existing deployment; reconcile before retry'
    files = manifest['files']
    assert 'index.html' in files
    for name, expected in files.items():
        relative = PurePosixPath(name)
        assert not relative.is_absolute() and '..' not in relative.parts
        assert name == 'index.html' or re.fullmatch(r'assets/[A-Za-z0-9_.-]+\.(js|css|woff2|png|svg|ico)', name)
        source = stage / 'dist' / relative
        assert not source.is_symlink() and source.resolve().is_relative_to(stage / 'dist')
        assert digest(source) == expected, 'Staged file mismatch: ' + name
    html = (stage / 'dist/index.html').read_text()
    for inline in re.findall(r'<script>(.*?)</script>', html, re.S):
        csp_hash = 'sha256-' + base64.b64encode(hashlib.sha256(inline.encode()).digest()).decode()
        assert csp_hash in INCLUDE.read_text(), 'Inline script needs a separate reviewed CSP update'
    backup.mkdir(mode=0o700)
    state = dict(release=str(release), previousRelease=str(previous), nginxSha256=manifest['nginxSha256'])
    (backup / 'rollback.json').write_text(json.dumps(state, indent=2))
    shutil.copyfile(stage / 'manifest.json', backup / 'manifest.json')
    release.mkdir(mode=0o755)
    # Existing browser tabs can still request assets from the previous build.
    old_assets = previous / 'qq-admin/assets'
    if old_assets.is_dir():
        shutil.copytree(old_assets, release / 'qq-admin/assets')
    for name in files:
        target = release / 'qq-admin' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stage / 'dist' / name, target)
        target.chmod(0o644)
        assert digest(target) == files[name]
    assert CURRENT.resolve() == previous and digest(INCLUDE) == manifest['nginxSha256']
    try:
        link(release)
        for name, expected in files.items():
            assert hashlib.sha256(served(name)).hexdigest() == expected, 'Served file mismatch: ' + name
        assert digest(INCLUDE) == manifest['nginxSha256']
    except Exception:
        if CURRENT.resolve() == release:
            link(previous)
        raise
    print(json.dumps({'release': str(release), 'backup': str(backup), 'filesVerified': len(files),
                      'nginx': 'unchanged', 'api': 'unchanged', 'qqServices': 'unchanged'}), flush=True)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--rollback':
        rollback(Path(sys.argv[2]))
    elif len(sys.argv) == 2:
        deploy(Path(sys.argv[1]))
    else:
        raise SystemExit(__doc__)
