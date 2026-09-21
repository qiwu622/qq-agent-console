# QQ Agent Console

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
