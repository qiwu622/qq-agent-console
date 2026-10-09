"""Build the reviewed source/static bundle; production hashes are preconditions."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
name = 'qq-panel-reliability-' + datetime.now().strftime('%Y%m%d-%H%M%S')
stage = ROOT/'.test-tmp'/name
stage.mkdir(parents=True)
files = {}


def copy(source, target):
    path = stage/target
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, path)
    files[target] = hashlib.sha256(path.read_bytes()).hexdigest()


for tree in ('infra/admin_panel', 'infra/native_harness'):
    for path in (ROOT/tree).rglob('*.py'):
        copy(path, path.relative_to(ROOT).as_posix())
copy(ROOT/'infra/native_harness/dsh_driver.mjs', 'infra/native_harness/dsh_driver.mjs')
for item in ('qq_gateway_watchdog.py', 'qq-gateway-watchdog.service', 'qq-gateway-watchdog.timer', 'qq-provider-relay.service'):
    copy(ROOT/'infra'/item, 'infra/'+item)
for item in ('main.py', 'bridge_runtime.py', 'context_server.py', 'transport_health.py', 'deployment_guard.py', 'group_inbox.py', 'task_ledger.py', 'runtime_profiles.py', 'native_runtime.py'):
    copy(ROOT/'plugin/astrbot_plugin_codex_qq_bridge'/item, 'plugin/'+item)
for path in (ROOT/'web/admin/dist').rglob('*'):
    if path.is_file():
        copy(path, 'dist/'+path.relative_to(ROOT/'web/admin/dist').as_posix())
for item in ('deploy.py', 'verify_runtime.py'):
    path = Path(__file__).parent/item
    if path.exists():
        copy(path, item)
expected = json.loads(Path(sys.argv[1]).read_text())
manifest = dict(release=name, buildTime=datetime.now(timezone.utc).isoformat(), expected=expected, files=files)
(stage/'manifest.json').write_text(json.dumps(manifest, indent=2))
archive = stage.with_suffix('.tar.gz')
with tarfile.open(archive, 'w:gz') as out:
    out.add(stage, arcname=name)
print(json.dumps(dict(stage=str(stage), archive=str(archive), files=len(files), release=name)))
