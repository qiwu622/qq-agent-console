"""Server-only isolated acceptance environment; production profiles stay intact."""
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

release=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(release))
from infra.admin_panel.state import PanelState,now_iso

root=Path('/root/data/temp/native-validation')
root.mkdir(mode=0o700,parents=True,exist_ok=True)
config=json.loads(Path('/etc/qq-agent-admin/config.json').read_text())
production=PanelState(config['stateDir'],config['bridgeDb'])
for path in (release/'plugin').iterdir():
    if path.is_dir():shutil.copytree(path,root/'code'/path.name,dirs_exist_ok=True)
for name in ('verify_native_runtime.py','verify_group_runtime.py'):
    shutil.copyfile(release/'scripts'/name,root/name)
spec=importlib.util.spec_from_file_location('validation_store',release/'plugin/astrbot_plugin_codex_qq_bridge/store.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
module.BridgeStore(str(root/'bridge.db'))
state=PanelState(root/'admin-panel',root/'bridge.db')
native=production.get('provider',config['nativeProviderId'])
pid='validation-claude'
state.put('provider',pid,dict(label='Ark Anthropic',protocol='anthropic',baseUrl='https://ark.cn-beijing.volces.com/api/plan',credentialStatus='untested',createdAt=now_iso()),secret=production.secret(native['id']))
import_path=Path('/root/data/tmp/native-provider-import.json')
if import_path.exists():
    data=json.loads(import_path.read_text())
    state.put('provider','validation-deepseek',dict(label='DeepSeek',protocol='openai_compatible',baseUrl=data['baseUrl'],credentialStatus='untested',createdAt=now_iso()),secret=data['apiKey'])
    import_path.unlink()
for scope in ('admin','public'):
    state.put('profile',scope,dict(scope=scope,harnessId='claude-code',providerId=pid,modelId='glm-5.3-flash',enableReasoning=True,reasoningEffort='high'))
connection=root/'admin-panel/native-connection.json'
if not connection.exists():
    connection.write_text(json.dumps(dict(endpoint='http://172.21.0.1:6194',token=secrets.token_urlsafe(40))))
    connection.chmod(0o600)
token=json.loads(connection.read_text())['token']
worker=dict(stateDir=str(root/'admin-panel'),bridgeDb=str(root/'bridge.db'),bridgeConfig=config['bridgeConfig'],jobsDir=str(root/'jobs'),host='172.21.0.1',port=6194,token=token,
            claude='/usr/bin/claude',node='/usr/bin/node',dsh='/opt/qq-native/node_modules/@deepseek-ai/dsh/lib/bin.js',mcp=str(release/'infra/qq-context-mcp.py'),contextSocket='/run/qq-native-validation/context.sock',verifiedImageModels={})
(root/'config.json').write_text(json.dumps(worker));(root/'config.json').chmod(0o600)
(root/'admin-panel/runtime-profiles.json').write_text(json.dumps(dict(nativeHarnesses=['claude-code','deepseek-harness'],profiles={p['scope']:p for p in state.list('profile')})))
units={
'qq-native-validation-context.socket':'''[Unit]
Description=Temporary scoped QQ validation socket
[Socket]
ListenStream=/run/qq-native-validation/context.sock
SocketMode=0660
SocketUser=root
SocketGroup=qqcodex
DirectoryMode=0755
RemoveOnStop=true
''',
'qq-native-validation-context.service':'''[Unit]
Description=Temporary QQ validation socket forward
Requires=qq-native-validation-context.socket
[Service]
ExecStart=/usr/lib/systemd/systemd-socket-proxyd 172.21.0.2:6196
NoNewPrivileges=yes
''',
'qq-native-validation.service':f'''[Unit]
Description=Isolated QQ native Harness acceptance broker
[Service]
WorkingDirectory={release}
Environment=PYTHONPATH={release}:/opt/qq-agent-admin/deps
Environment=QQ_NATIVE_CONFIG={root}/config.json
ExecStart=/usr/bin/python3 -m infra.native_harness.service
UMask=0077
'''}
for name,text in units.items():Path('/etc/systemd/system',name).write_text(text)
subprocess.run(['systemctl','daemon-reload'],check=True)
subprocess.run(['systemctl','restart','qq-native-validation-context.socket','qq-native-validation'],check=True)
print(json.dumps(dict(prepared=True,productionProfilesChanged=False)))
