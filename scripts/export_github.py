"""Build a source-only publication tree; no operator history or runtime data.

The destination must be new. Publishing is a separate, explicit git operation.
This export deliberately does not preserve the maintenance checkout's history.
"""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

root=Path(__file__).resolve().parents[1]
destination=Path(sys.argv[1]).resolve()
if destination.exists():raise SystemExit('Destination already exists; review it instead of overwriting')
destination.mkdir(parents=True)
allowed_suffixes={'.py','.mjs','.cjs','.js','.ts','.tsx','.css','.html','.json','.yaml','.yml','.toml','.txt','.md','.sh','.ps1','.service','.socket','.timer','.target','.apparmor','.jq','.patch','.conf','.svg'}
trees=('plugin','infra','deploy','tests','reference/astrbot_plugin_hapi_connector','web/admin/src','codex-skills/qq-astrbot-tools')
sources=[]
for tree in trees:
    for path in (root/tree).rglob('*'):
        if not path.is_file() or any(part in ('__pycache__','node_modules','dist','results') for part in path.parts):continue
        if '.backup' in path.name or path.suffix in ('.bak','.orig'):continue
        if path.suffix in allowed_suffixes or path.name in ('LICENSE','qq-context','LICENSE.opencode-proxy'):sources.append(path)
for name in ('package.json','package-lock.json','index.html','tsconfig.json','tsconfig.node.json','vite.config.ts','postcss.config.js','tailwind.config.js'):
    sources.append(root/'web/admin'/name)
for name in ('check.py','export_github.py','package_native_harness.py','prepare_native_validation.py','verify_native_runtime.py','verify_group_runtime.py','select_native_validation.py','deploy_native_harness.py','verify_native_deployment.py','verify_panel_runtime.py','verify_history_recovery.py'):
    sources.append(root/'scripts'/name)
sources.append(root/'web/admin/qa/panel-regression.cjs')
sources.extend((root/'docs/adr').glob('*.md'))
sources.append(root/'docs/native-harness-acceptance.md')
sources.append(root/'docs/timetables.md')
sources.append(root/'docs/standalone.md')
sources.append(root/'requirements.txt')
sources.append(root/'scripts/package_standalone.py')
sources.append(root/'CONTEXT.md')
sources.append(root/'install_plugin.py')
# Maintenance stores publication docs separately; exported checkouts use the root.
readme_directory=root/'docs/publication' if (root/'docs/publication').is_dir() else root
readme_targets={readme_directory/name:name for name in ('README.md','README.zh-CN.md')}
sources.extend(readme_targets)
findings=[]
hashes={}
for source in sources:
    relative=Path(readme_targets[source]) if source in readme_targets else source.relative_to(root)
    raw=source.read_bytes()
    text=raw.decode('utf8','replace')
    patterns={'private-key':r'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----',
              'github-token':r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})',
              'provider-key':r'\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{28,}',
              'literal-bearer':r'Bearer [A-Za-z0-9_.-]{45,}'}
    for kind,pattern in patterns.items():
        for match in re.finditer(pattern,text):
            findings.append(dict(file=str(relative),line=text.count('\n',0,match.start())+1,kind=kind))
    target=destination/relative
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_bytes(raw)
    hashes[str(relative).replace('\\','/')]=hashlib.sha256(raw).hexdigest()
if findings:
    print(json.dumps({'secretScan':'FAILED','findings':findings},indent=2));raise SystemExit(1)
(destination/'.gitignore').write_text('''__pycache__/
*.pyc
*.db*
*.sqlite*
*.env
.env*
!.env.example
auth.json
vault.key
*.pem
*.key
native-connection.json
runtime-profiles.json
node_modules/
dist/
.test-tmp/
backups/
data/
results/
''')
(destination/'requirements-dev.txt').write_text('aiohttp==3.12.15\ncryptography==50.0.1\njsonschema==4.25.1\n')
(destination/'.gitattributes').write_text('* text=auto eol=lf\n*.ps1 text eol=crlf\n')
workflow=destination/'docs/github-actions.example.yml'
workflow.parent.mkdir(parents=True,exist_ok=True)
workflow.write_text('''name: Validate source
on: [push, pull_request]
permissions:
  contents: read
jobs:
  tests:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: pip install -r requirements-dev.txt
      - run: python scripts/check.py
      - uses: actions/setup-node@v4
        with:
          node-version: '24'
          cache: npm
          cache-dependency-path: web/admin/package-lock.json
      - run: npm ci && npm run build
        working-directory: web/admin
''')
(destination/'THIRD_PARTY_NOTICES.md').write_text('''# Third-party code

`reference/astrbot_plugin_hapi_connector` contains the deployed integration fork of
https://github.com/LiJinHao999/astrbot_plugin_hapi_connector, authored by LiJinHao999.
Its AGPL-3.0 license is retained in that directory. Modified session, permission,
attachment and notification code is included for reproducible integration tests.

QQ Tools is an external AstrBot plugin:
https://github.com/YUMU1658/astrbot_plugin_qq_tools . It is not vendored here.
Install it separately to enable its registered QQ platform tools.

OpenCode proxy deployment downloads the pinned v46 release of
https://github.com/zkygwxf-bot/opencode-proxy (MIT).
The license is retained in deploy/opencode-proxy/LICENSE.opencode-proxy.
Upstream runtime code and session identities are not committed to this repository.

Claude Code and DeepSeek Harness are installed dependencies, not copied binaries.
DSH adapter targets @deepseek-ai/dsh 0.1.0-rc.8.
See each dependency's own license. This private snapshot does not grant a new
license to unpublished first-party code or change any upstream license.
''')
print(json.dumps(dict(destination=str(destination),files=len(hashes),secretScan='PASS',historyIncluded=False)))
