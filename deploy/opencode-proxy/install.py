"""Install the reviewed v46 bundle as a private service; do not switch QQ yet."""
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import subprocess
import sys
import zipfile

BUNDLE_SHA256='adae66637631af61be3cccf1c27867dbea07b5ae4e7f73c6834ff5e57e57aae3'
release=Path('/opt/opencode-proxy/releases/v46-20261007')
state=Path('/var/lib/opencode-proxy')
settings=Path('/etc/opencode-proxy')
unit=Path('/etc/systemd/system/opencode-proxy.service')
nginx=Path('/etc/nginx/conf.d/qq-opencode-proxy.conf')
support=Path(__file__).resolve().parent
for name in ('gateway.mjs','responses.mjs','opencode-responses.service','LICENSE.opencode-proxy'):
    assert (support/name).is_file(),'Missing deployment support file: '+name
raw=Path(sys.argv[1]).read_bytes()
assert hashlib.sha256(raw).hexdigest()==BUNDLE_SHA256,'Bundle checksum mismatch'
assert not release.exists() and not unit.exists() and not nginx.exists(),'Existing installation must be reviewed'
try:account=pwd.getpwnam('opencode-proxy')
except KeyError:
    subprocess.run(['useradd','--system','--home-dir',str(state),'--shell','/usr/sbin/nologin','opencode-proxy'],check=True)
    account=pwd.getpwnam('opencode-proxy')
release.mkdir(parents=True,mode=0o755)
state.mkdir(parents=True,mode=0o700)
os.chown(state,account.pw_uid,account.pw_gid)
settings.mkdir(mode=0o700,exist_ok=True)
with zipfile.ZipFile(io.BytesIO(raw)) as archive:
    expected={'proxy.mjs','tools-chat.json','tools-responses.json','package.json','session.json','README.txt','start.sh'}
    assert set(archive.namelist())==expected,'Unexpected bundle contents'
    for name in expected:
        target=state/name if name=='session.json' else release/name
        target.write_bytes(archive.read(name));target.chmod(0o600 if name=='session.json' else 0o644)
        if name=='session.json':os.chown(target,account.pw_uid,account.pw_gid)
proxy=release/'proxy.mjs'
source=proxy.read_text()
assert source.count('server.listen(PORT, () => {')==1
source=source.replace('server.listen(PORT, () => {','server.listen(PORT, process.env.HOST || "127.0.0.1", () => {')
source=source.replace('path.join(DIR, "session.json")','path.join(process.env.STATE_DIR || DIR, "session.json")')
proxy.write_text(source)
subprocess.run(['node','--check',str(proxy)],check=True)
for name in ('gateway.mjs','responses.mjs'):
    shutil.copyfile(support/name,release/name)
    (release/name).chmod(0o644)
shutil.copyfile(support/'LICENSE.opencode-proxy',release/'LICENSE')
shutil.copyfile(support/'opencode-responses.service','/etc/systemd/system/opencode-responses.service')
token=secrets.token_urlsafe(36)
client={'baseUrl':'http://172.21.0.1:8788/v1','token':token,'upstream':'OpenCode Zen','release':'v46','bundleSha256':BUNDLE_SHA256}
(settings/'client.json').write_text(json.dumps(client,indent=2));(settings/'client.json').chmod(0o600)
unit.write_text(f'''[Unit]
Description=QQ internal OpenCode model API proxy
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=opencode-proxy
Group=opencode-proxy
WorkingDirectory={release}
ExecStart=/usr/bin/node --max-old-space-size=192 {proxy}
Environment=HOST=127.0.0.1 PORT=8789 STATE_DIR={state} TZ=Asia/Shanghai
Restart=on-failure
RestartSec=5
TimeoutStopSec=20
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={state}
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
MemoryHigh=256M
MemoryMax=384M
TasksMax=48
[Install]
WantedBy=multi-user.target
''')
nginx.write_text('''server {
    listen 172.21.0.1:8788;
    server_name _;
    client_max_body_size 48m;
    access_log off;
    if ($http_authorization != "Bearer '''+token+'''") { return 401; }
    location = /v1/responses {
        proxy_pass http://127.0.0.1:8790;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Authorization "";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 360s;
    }
    location / {
        proxy_pass http://127.0.0.1:8789;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Authorization "";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 360s;
        proxy_send_timeout 60s;
    }
}
''')
nginx.chmod(0o600)
check=subprocess.run(['nginx','-t'],capture_output=True,text=True)
if check.returncode:
    nginx.unlink()
    raise RuntimeError('nginx validation failed; new listener removed')
subprocess.run(['systemctl','daemon-reload'],check=True)
subprocess.run(['systemctl','enable','--now','opencode-proxy'],check=True)
subprocess.run(['systemctl','enable','--now','opencode-responses'],check=True)
subprocess.run(['systemctl','reload','nginx'],check=True)
print(json.dumps({'installed':True,'service':'opencode-proxy','baseUrl':client['baseUrl'],'QQConfigurationChanged':False,'upstreamKeyRequired':False}))
