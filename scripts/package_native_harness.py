"""Package only code used by native acceptance/deployment, never runtime data."""
import hashlib
import json
from pathlib import Path
import tarfile

root=Path(__file__).resolve().parents[1]
target=root/'.test-tmp/native-harness.tgz'
target.parent.mkdir(exist_ok=True)
files=[]
for directory in ('infra/native_harness','infra/admin_panel','plugin/astrbot_plugin_codex_qq_bridge'):
    files += [p for p in (root/directory).iterdir() if p.suffix in ('.py','.mjs','.json')]
files += [root/'infra/qq-context-mcp.py']
files += [root/'scripts'/name for name in ('prepare_native_validation.py','verify_native_runtime.py','verify_group_runtime.py','select_native_validation.py','deploy_native_harness.py') if (root/'scripts'/name).exists()]
with tarfile.open(target,'w:gz') as archive:
    for file in files:archive.add(file,arcname=str(file.relative_to(root)).replace('\\','/'))
print(json.dumps(dict(archive=str(target),files=len(files),sha256=hashlib.sha256(target.read_bytes()).hexdigest())))
