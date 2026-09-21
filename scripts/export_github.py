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
trees=('plugin','infra','deploy','tests','reference/astrbot_plugin_hapi_connector','web/admin/src')
sources=[]
for tree in trees:
    for path in (root/tree).rglob('*'):
        if not path.is_file() or any(part in ('__pycache__','node_modules','dist','results') for part in path.parts):continue
        if '.backup' in path.name or path.suffix in ('.bak','.orig'):continue
        if path.suffix in allowed_suffixes or path.name in ('LICENSE','qq-context'):sources.append(path)
for name in ('package.json','package-lock.json','index.html','tsconfig.json','tsconfig.node.json','vite.config.ts','postcss.config.js','tailwind.config.js'):
    sources.append(root/'web/admin'/name)
for name in ('check.py','export_github.py','package_native_harness.py','prepare_native_validation.py','verify_native_runtime.py','verify_group_runtime.py','select_native_validation.py','deploy_native_harness.py','verify_native_deployment.py','verify_panel_runtime.py'):
    sources.append(root/'scripts'/name)
sources.append(root/'web/admin/qa/panel-regression.cjs')
sources.extend((root/'docs/adr').glob('*.md'))
sources.append(root/'docs/native-harness-acceptance.md')
sources.append(root/'CONTEXT.md')
sources.append(root/'install_plugin.py')
findings=[]
hashes={}
for source in sources:
    relative=source.relative_to(root)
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

Claude Code and DeepSeek Harness are installed dependencies, not copied binaries.
DSH adapter targets @deepseek-ai/dsh 0.1.0-rc.8.
See each dependency's own license. This private snapshot does not grant a new
license to unpublished first-party code or change any upstream license.
''')
(destination/'README.md').write_text('''# QQ Agent Console

QQ agent bridge with an authenticated React management console. Model providers,
selected models and Harness implementations are separate configuration objects.

## Components

- `plugin/astrbot_plugin_codex_qq_bridge`: QQ routing, persistent inbox, ownership,
  task ledger, follow-up watches, scoped tools, attachments and delivery receipts.
- `infra/admin_panel`: authenticated API, encrypted provider vault, model discovery
  and immutable per-turn model profiles.
- `infra/native_harness`: isolated Claude Code / DeepSeek Harness worker broker.
- `web/admin`: light mode by default, optional cyberpunk night mode; tasks,
  conversations, providers/models, execution nodes, knowledge and diagnostics.
- `deploy/qq-pc-worker`: optional Windows/WSL desktop bridge and tunnel support.
- `reference/astrbot_plugin_hapi_connector`: licensed integration dependency fork.

## Develop and test

Use Python 3.12+ and Node 22+. The native worker requires Linux with systemd.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/check.py
cd web/admin
npm ci
npm run build
npm run dev
```

The frontend uses same-origin `/admin/api/v1`. Explicit `?mode=demo` enables
local fixtures; API errors never fall back to simulated production results.
For browser regression tests install Playwright in a separate test environment,
set `PLAYWRIGHT_MODULE` if necessary, serve the production build, and run
`node web/admin/qa/panel-regression.cjs` with `PANEL_URL` set to that server.

## Integration

Install AstrBot, its OneBot/QQ adapter, the HAPI connector fork and optionally QQ
Tools. Run isolated HAPI admin/public nodes for Codex. Configure the bridge in
AstrBot using `_conf_schema.json`; administrator access requires the configured
QQ ID in a private window. Never grant group messages administrator authority.

Run the panel using `python -m infra.admin_panel.app` with `QQ_PANEL_CONFIG`
pointing at a root-readable JSON configuration. It requires `stateDir`,
`bridgeDb`, `bridgeConfig`, `origin`, `nativeProviderId` and `runtimeEnabled`.
It reuses AstrBot administrator authentication and issues its own secure session.
Deploy it behind HTTPS on the same origin as the frontend. Secrets stay in its
encrypted vault; keep the vault key outside Git and back it up separately.

The native broker runs `python -m infra.native_harness.service` with
`QQ_NATIVE_CONFIG`. Install Claude Code and pin DSH to `0.1.0-rc.8`.
The broker launches each task under a dynamic UID with a private temporary
directory. QQ actions use the authenticated Unix socket and an expiring token
bound to the original window. Workers do not load host user plugins or hooks.
Default native capabilities are conversation and scoped QQ tools; direct shell
and host filesystem tools are disabled. Desktop actions remain permission-gated
QQ tools. Native file export requires a dedicated transfer path and is not
represented as supported merely because a CLI returns a local filename.

Native workers poll the persistent inbox for insertions. Unread arrivals remain
for the next round; transport failure never acknowledges delivery. Terminal CLI
events, model confirmation and task receipts are checked separately from QQ send
success. Interrupted jobs are not automatically replayed. Image support must be
explicitly verified per provider/model before it can produce an image receipt.

Existing operator deployment scripts contain environment-specific assumptions.
Review addresses, account names and paths before using them on another server.
`prepare_native_validation.py` and `verify_native_runtime.py` are acceptance
harnesses for an existing AstrBot installation; they use disposable records and
a fake QQ sending endpoint. They are not unattended fresh-server installers.

## Publication boundaries

This is a source-only private repository. Chat logs, databases, credentials,
SSH keys, local CLI configuration and operator incident history are excluded.
Computer power control remains outside the implemented scope.
See `THIRD_PARTY_NOTICES.md` before considering a public release.
''',encoding='utf8')
print(json.dumps(dict(destination=str(destination),files=len(hashes),secretScan='PASS',historyIncluded=False)))
