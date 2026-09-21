"""Server-side native adapter rollout after isolated acceptance tests pass.

Backs up the exact files and SQLite snapshots it changes. Existing default
profiles are preserved. The rollback restores code/config, retaining task data.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time

release=Path(sys.argv[1]).resolve()
assert release.parent==Path('/opt/qq-agent-native/releases')
sys.path.insert(0,str(release))
from infra.admin_panel.state import PanelState,now_iso

cfgpath=Path('/etc/qq-agent-admin/config.json')
config=json.loads(cfgpath.read_text())
data=Path(config['bridgeDb']).parent
plugin=Path('/root/data/plugins/astrbot_plugin_codex_qq_bridge')
nativecfg=Path('/etc/qq-agent-native/config.json')
unit=Path('/etc/systemd/system/qq-agent-native.service')
panelroot=Path('/opt/qq-agent-admin/current').resolve()
backup=Path('/root/data/backups')/('qq-native-'+time.strftime('%Y%m%d-%H%M%S'))


def run(*args):subprocess.run(args,check=True,timeout=60)


def idle():
    with sqlite3.connect(data/'bridge.db') as db:
        assert db.execute('SELECT count(*) FROM context_tokens WHERE expires_at>?',(time.time(),)).fetchone()[0]==0,'Active QQ tasks; postpone rollout'


def unchanged(changes):
    expected=json.loads((release/'production-baseline.json').read_text())
    assert set(expected)=={str(path) for path in changes},'Baseline must cover every changed code file'
    for path in changes:
        actual=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        assert actual==expected[str(path)],f'Production file changed since review: {path}'


def atomic(path,raw,mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.next')
    temporary.write_bytes(raw);temporary.chmod(mode);os.replace(temporary,path)


if '--rollback' in sys.argv:
    source=Path(sys.argv[-1]).resolve()
    assert source.parent==Path('/root/data/backups') and source.name.startswith('qq-native-')
    saved=json.loads((source/'rollback.json').read_text())
    idle()
    subprocess.run(['systemctl','disable','--now','qq-agent-native'],check=False)
    for target,entry in saved['files'].items():
        path=Path(target)
        if entry:atomic(path,(source/entry['file']).read_bytes(),entry['mode'])
        elif path.exists():path.unlink()
    run('systemctl','daemon-reload');run('systemctl','restart','qq-agent-admin')
    run('docker','restart','--time','25','astrbot')
    print(json.dumps(dict(rolledBack=True,taskRecordsRetained=True)));raise SystemExit

idle()
assert (release/'acceptance.json').exists(),'Missing real Harness acceptance record'
acceptance=json.loads((release/'acceptance.json').read_text())
assert acceptance.get('claude-code',{}).get('private') and acceptance['claude-code'].get('insert') and acceptance['claude-code'].get('images')
assert acceptance.get('deepseek-harness',{}).get('private') and acceptance['deepseek-harness'].get('insert')
backup.mkdir(mode=0o700,parents=True)
changes={}
for name in ('bridge_runtime.py','runtime_profiles.py','native_runtime.py','main.py'):
    changes[plugin/name]=release/'plugin/astrbot_plugin_codex_qq_bridge'/name
changes[panelroot/'infra/admin_panel/app.py']=release/'infra/admin_panel/app.py'
unchanged(changes)
others=[cfgpath,nativecfg,unit,data/'admin-panel/native-connection.json',data/'admin-panel/runtime-profiles.json']
saved={'files':{}}
for target in [*changes,*others]:
    entry=None
    if target.exists():
        name=str(len(saved['files']))+'.backup';shutil.copyfile(target,backup/name)
        entry=dict(file=name,mode=target.stat().st_mode&0o777)
    saved['files'][str(target)]=entry
(backup/'rollback.json').write_text(json.dumps(saved,indent=2))
for source in (data/'bridge.db',data/'admin-panel/panel.db'):
    one=sqlite3.connect(source);two=sqlite3.connect(backup/source.name);one.backup(two);one.close();two.close()
state=PanelState(config['stateDir'],config['bridgeDb'])
validation=PanelState('/root/data/temp/native-validation/admin-panel','/root/data/temp/native-validation/bridge.db')
for source_id,target_id,label in [('validation-claude','native-claude-ark','Ark · Anthropic（Claude Code）'),('validation-deepseek','native-deepseek','DeepSeek（DSH）')]:
    source=validation.get('provider',source_id)
    if not state.get('provider',target_id,False):
        state.put('provider',target_id,{k:v for k,v in {**source,'label':label,'credentialRef':'vault:'+target_id,
            'credentialStatus':'valid','discoveredModelsCount':0,'isDefault':False,'createdAt':now_iso(),'lastTestTime':now_iso()}.items() if k not in ('id','version')},secret=validation.secret(source_id),create=True)
connection=dict(endpoint='http://172.21.0.1:6194',token=secrets.token_urlsafe(40))
worker=dict(stateDir=config['stateDir'],bridgeDb=config['bridgeDb'],bridgeConfig=config['bridgeConfig'],
    jobsDir=str(data/'native-jobs'),host='172.21.0.1',port=6194,token=connection['token'],
    claude='/usr/bin/claude',node='/usr/bin/node',dsh='/opt/qq-native/node_modules/@deepseek-ai/dsh/lib/bin.js',
    mcp=str(release/'infra/qq-context-mcp.py'),contextSocket='/run/qq-context/context.sock',
    verifiedImageModels={'native-claude-ark':['glm-5.3-flash']})
if acceptance['deepseek-harness'].get('images'):worker['verifiedImageModels']['native-deepseek']=['deepseek-v4-pro']
config['nativeHarnesses']=['claude-code','deepseek-harness']
service=f'''[Unit]
Description=QQ scoped native Harness broker
After=network-online.target qq-context-unix.socket
Requires=qq-context-unix.socket
[Service]
WorkingDirectory={release}
Environment=PYTHONPATH={release}:/opt/qq-agent-admin/deps
Environment=QQ_NATIVE_CONFIG={nativecfg}
ExecStart=/usr/bin/python3 -m infra.native_harness.service
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={data}
MemoryMax=180M
TasksMax=40
[Install]
WantedBy=multi-user.target
'''
idle()
unchanged(changes)
run('systemctl','stop','qq-native-validation')
for target,source in changes.items():atomic(target,source.read_bytes(),0o644)
atomic(cfgpath,json.dumps(config).encode())
atomic(nativecfg,json.dumps(worker).encode())
atomic(data/'admin-panel/native-connection.json',json.dumps(connection).encode())
atomic(unit,service.encode(),0o644)
run('systemctl','daemon-reload')
run('systemctl','enable','--now','qq-agent-native')
run('systemctl','restart','qq-agent-admin')
run('docker','restart','--time','25','astrbot')
print(json.dumps(dict(deployed=True,backup=str(backup),defaultsPreserved=True,
    rollback=f'PYTHONPATH=/opt/qq-agent-admin/deps python3 {release}/scripts/deploy_native_harness.py {release} --rollback {backup}')))
