#!/usr/bin/env python3
"""One-time installer. Receives private JSON via encrypted SSH stdin, not argv.

Input: config, token, compressed_sha256, unit, wrapper, rollback.
The verified official release archive must already be staged by the operator.
Existing installations are deliberately refused instead of overwritten.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    if os.geteuid() != 0:
        raise RuntimeError('requires root')
    data = json.load(sys.stdin)
    config_dir = Path('/etc/codex-egress')
    install_dir = Path('/opt/codex-egress')
    if config_dir.exists() or install_dir.exists():
        raise RuntimeError('installation exists; inspect before updating')
    if not os.access('/opt/codex-official-cli/node_modules/.bin/codex', os.X_OK):
        raise RuntimeError('install the isolated official CLI first')
    archive = Path('/root/data/tmp/mihomo-codex-egress-upload.gz')
    if hashlib.sha256(archive.read_bytes()).hexdigest() != data['compressed_sha256']:
        raise RuntimeError('release checksum mismatch')
    os.umask(0o077)
    config_dir.mkdir(mode=0o700)
    install_dir.mkdir(mode=0o755)
    install_dir.chmod(0o755)
    binary = install_dir / 'mihomo'
    binary.write_bytes(gzip.decompress(archive.read_bytes()))
    binary.chmod(0o755)
    (config_dir / 'config.json').write_text(json.dumps(data['config']))
    (config_dir / 'client.json').write_text(json.dumps({'token': data['token']}))
    # Verify configuration without revealing diagnostic lines that may contain
    # sensitive subscription fields. The file can be inspected locally by root.
    check = subprocess.run([str(binary), '-t', '-d', str(install_dir), '-f', str(config_dir/'config.json')], capture_output=True)
    if check.returncode:
        (config_dir/'validation.log').write_bytes(check.stdout + check.stderr)
        raise RuntimeError('configuration rejected; root-only validation.log saved')
    files = {
        '/etc/systemd/system/codex-egress.service': (data['unit'], 0o644),
        '/usr/local/bin/codex-official': (data['wrapper'], 0o755),
        '/opt/codex-egress/rollback.sh': (data['rollback'], 0o700),
    }
    for filename, (content, mode) in files.items():
        p = Path(filename)
        if p.exists():
            raise RuntimeError('destination already exists')
        p.write_text(content)
        p.chmod(mode)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', 'codex-egress.service'], check=True, capture_output=True)
    archive.unlink()
    print(json.dumps({'installed': True, 'configValidated': True}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Do not echo payload, proxy URLs, tokens, or upstream credentials.
        print(json.dumps({'installed': False, 'errorType': type(exc).__name__}), file=sys.stderr)
        sys.exit(1)
