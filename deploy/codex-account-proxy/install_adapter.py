"""Install staged non-secret sources; account/proxy credentials stay root-only.

Run as root: python3 install_adapter.py /root/path/to/staged/sources
This does not change QQ profiles or restart QQ runners.
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request


def atomic(path, content, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp=path.with_name(path.name+'.next')
    temp.write_bytes(content);temp.chmod(mode);os.replace(temp,path)


def main(stage):
    assert os.geteuid()==0, 'Run as root'
    stage=Path(stage).resolve()
    sources=('official_adapter.py','oauth_refresh.py','qq-official-adapter.service')
    assert all((stage/name).is_file() for name in sources), 'Staged sources missing'
    for private in ('/root/.codex-official/auth.json','/etc/codex-egress/client.json'):
        p=Path(private);assert p.stat().st_uid==0 and p.stat().st_mode & 0o077==0, 'Private credential permissions are unsafe'
    backup=Path('/root/qq-official-backups')/time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())
    backup.mkdir(parents=True,mode=0o700)
    dest=Path('/opt/qq-official-adapter');dest.mkdir(mode=0o755,exist_ok=True)
    conf=Path('/etc/qq-official-adapter');conf.mkdir(mode=0o700,exist_ok=True);conf.chmod(0o700)
    writes={dest/name:(stage/name).read_bytes() for name in sources if name.endswith('.py')}
    unit=Path('/etc/systemd/system/qq-official-adapter.service')
    writes[unit]=(stage/'qq-official-adapter.service').read_bytes()
    token=conf/'token'
    if not token.exists():writes[token]=(secrets.token_urlsafe(48)+'\n').encode()
    config=conf/'config.json'
    if not config.exists():
        writes[config]=json.dumps(dict(tokenFile=str(token),authFile='/root/.codex-official/auth.json',
          proxyConfigFile='/etc/codex-egress/client.json',serviceTier='priority',
          auditFile='/var/lib/qq-official-adapter/audit.jsonl',concurrency=2)).encode()
    manifest={}
    for i,(path,content) in enumerate(writes.items()):
        prior='file-'+str(i) if path.exists() else None
        if prior:shutil.copy2(path,backup/prior)
        manifest[str(path)]=prior
        atomic(path,content,0o644 if path==unit else 0o600)
    atomic(backup/'manifest.json',json.dumps(manifest).encode())
    for command in (['systemctl','daemon-reload'],['systemctl','enable','qq-official-adapter.service'],['systemctl','restart','qq-official-adapter.service']):
        subprocess.run(command,check=True,timeout=45,stdout=subprocess.DEVNULL)
    header={'Authorization':'Bearer '+token.read_text().strip()}
    for _ in range(20):
        try:
            request=urllib.request.Request('http://127.0.0.1:6197/health',headers=header)
            with urllib.request.urlopen(request,timeout=3) as response:health=json.load(response)
            assert health==dict(status='ready',model='gpt-6-astra',effort='high',tier='priority')
            print(json.dumps(dict(installed=True,health=health,backup=str(backup))));return
        except (OSError,ValueError):time.sleep(.5)
    raise RuntimeError('Adapter readiness failed; QQ selection remains unchanged. Restore files from backup manifest.')


if __name__=='__main__':main(sys.argv[1])
