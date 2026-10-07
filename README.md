# QQ Agent Console

**Run agent tasks from QQ. Manage conversations, models, and execution from one console.**

**English** · [简体中文](README.zh-CN.md)

QQ Agent Console connects QQ group chats and private messages to agent runtimes, with a web console for following tasks and configuring how they run. It combines an AstrBot bridge, a persistent task ledger, a management API, and a React frontend.

Send a request in QQ, add images or follow-up instructions while it runs, and inspect its progress in the console. Model providers, selected models, and agent runtimes—called **Harnesses**—are configured separately. The current adapters are **Codex**, **Claude Code**, and **DeepSeek Harness (DSH)**.

> **Project status:** an integrated, self-hosted system with deployment and acceptance tooling. The frontend can be previewed on its own; connecting a real bot requires AstrBot and execution services. The server scripts contain deployment-specific paths and are not a universal one-command installer.

[Preview locally](#preview-locally) · [Features](#features) · [Harness support](#harness-support) · [Deployment](#deployment) · [Verification](#verification)

## Features

### Conversations that can continue while an agent works

- **Persistent inbox:** messages and attachments are recorded before execution. A group can add requests while a task is running.
- **Attributed replies:** requests, attachments, permissions, and replies stay associated with their sender and original message.
- **Follow-up collection:** an agent can use `qq_watch_followups` to collect more messages from the same sender, including images without another mention. By default, a watch lasts up to five minutes or twelve messages and can collect messages that arrived before it opened.
- **Separate execution lanes:** administrator and public tasks each have an execution slot, so a long group task does not occupy the administrator slot.
- **Explicit outcomes:** progress, requests for input, blocked tasks, and final results are distinct. Sending text or losing a connection does not by itself complete a task.

### A console for operating the bot

The interface defaults to **light mode**, with an optional **cyberpunk dark mode**.

| Page | What it provides |
|---|---|
| Workbench | Active work, items requiring attention, and component health |
| Tasks | Task state, progress, results, attachments, and available task actions |
| Conversations | Group and private conversation records linked to tasks |
| Devices & Nodes | Execution nodes and their reported connectivity |
| Models & Harness | Provider connections, model discovery, and administrator/public execution profiles |
| Memory & Docs | Saved information with scope and editing controls |
| System & Audit | Diagnostics, integration information, and management audit records |

### Providers, models, and Harnesses are separate

| Concept | Configures |
|---|---|
| **Provider** | Website URL, API base URL, protocol, and credential |
| **Model** | The model ID fetched from the provider or entered manually |
| **Harness** | The runtime that manages a turn and invokes tools |
| **Execution profile** | A provider + model + Harness + reasoning setting for administrator or public tasks |

In **Models & Harness**, add a provider, test model discovery, select a returned model ID or enter one manually, then save a compatible execution profile. A website address is informational; discovery connects to the provider's **API**, not a scraped webpage.

Discovery supports OpenAI-compatible, Anthropic, and Gemini model-list endpoints. Custom protocols require manual model IDs. Discovery support does **not** imply that a Harness supports that provider. Profile validation checks adapter restrictions; changes apply to **new turns**, while running turns retain their original configuration.

## Architecture

```mermaid
flowchart LR
    QQ[QQ groups and private chats] --> Bot[AstrBot bridge]
    Bot <--> Ledger[(Inbox, tasks and receipts)]
    UI[Web console] --> API[Management API]
    API --> Ledger
    API --> Profiles[Providers and execution profiles]
    Profiles --> Bot
    Bot --> HAPI[HAPI / Codex]
    Bot --> Native[Native worker broker]
    Native --> Claude[Claude Code]
    Native --> DSH[DeepSeek Harness]
    HAPI <--> Tools[Task-scoped QQ tools]
    Claude <--> Tools
    DSH <--> Tools
    Tools --> Bot
    Tools -. authorized desktop actions .-> PC[Optional Windows / WSL bridge]
```

The bridge ledger supplies task state to both QQ and the console. Execution completion, task completion, and QQ delivery are checked separately. Interrupted external operations are not automatically replayed.

Native workers use a dynamic system user and a private temporary directory. They receive a task-scoped credential for the QQ tool gateway; saved provider keys are never returned by the management API. Optional desktop integration uses its own authenticated bridge and administrator permissions.

## Harness support

This table describes the implemented adapters and the recorded acceptance run on **2026-09-21**, not every possible upstream model.

| Harness | Provider requirement | Verified behavior | Current boundary |
|---|---|---|---|
| **Codex** | The provider configured on the connected HAPI/Codex node | Existing QQ execution chain; post-deployment model and reasoning confirmation | Creating a provider in the panel does not reconfigure the node's upstream connection |
| **Claude Code** | Anthropic-compatible API | Private chat, four interleaved senders, and four separate images with `glm-5.3-flash` | Images require an explicitly verified provider/model pair |
| **DeepSeek Harness** | DeepSeek-compatible Chat Completions API, including its thinking fields | Private chat and four interleaved senders with `deepseek-v4-pro` | The tested image route was unsupported and is not enabled |

Acceptance used Claude Code **2.1.161** and DSH **0.1.0-rc.8**. DSH's dependency graph is pinned in its [runtime lockfile](infra/native_harness/runtime/package-lock.json).

Native Claude Code and DSH workers currently provide conversation and authorized QQ tools. Direct host shell/filesystem tools and export from the workers' temporary directories are not enabled. Switching Harness does not migrate a native CLI session; continuity comes from the QQ task and conversation records. Computer power control is outside this release.

See [native worker setup](infra/native_harness/README.md) and the [acceptance record](docs/native-harness-acceptance.md).

## Preview locally

**Requirements:** Node.js 22+ and npm. A frontend preview does not need QQ credentials or a running bot.

From the repository root:

```sh
cd web/admin
npm ci
npm run dev -- --host 127.0.0.1
```

Open **[http://127.0.0.1:5173/?mode=demo](http://127.0.0.1:5173/?mode=demo)**. If that port is occupied, use the port printed by Vite.

`?mode=demo` explicitly loads sample data without connecting to your QQ account. Without that parameter, the panel uses the real API; API errors never silently switch it to demo data.

For a production frontend build, run `npm run build` in `web/admin`. The output is `web/admin/dist/`; relative asset paths support `/` and subpaths such as `/qq-admin/`.

## Deployment

### 1. Connect the bot and execution services

The integrated deployment needs:

- Python **3.12+**, Node.js **22+**, and AstrBot with a working QQ/OneBot connection.
- The [QQ bridge](plugin/astrbot_plugin_codex_qq_bridge/) and included [HAPI connector fork](reference/astrbot_plugin_hapi_connector/).
- Separate administrator/public HAPI execution environments for the Codex route.
- Linux **systemd**, with `DynamicUser` and `LoadCredential`, for native Claude Code and DSH workers.
- An HTTPS reverse proxy; Windows/WSL only if desktop access is needed.

Configure the bridge in AstrBot using its [configuration schema](plugin/astrbot_plugin_codex_qq_bridge/_conf_schema.json). Replace the deployment-specific administrator QQ ID, paths, node names, and endpoints. Only the configured administrator's **private window** can enter the administrator execution lane; group messages retain public permissions.

Additional QQ platform tools come from a separately installed QQ Tools plugin, which is not bundled here. See [third-party notices](THIRD_PARTY_NOTICES.md).

### 2. Configure the management API

Use a dedicated Python environment and install dependencies from the repository root:

```sh
python -m pip install -r requirements-dev.txt
```

Set `QQ_PANEL_CONFIG` to a private JSON configuration file. Adapt this example to your AstrBot installation:

```json
{
  "stateDir": "/var/lib/astrbot/plugin_data/astrbot_plugin_codex_qq_bridge/admin-panel",
  "bridgeDb": "/var/lib/astrbot/plugin_data/astrbot_plugin_codex_qq_bridge/bridge.db",
  "bridgeConfig": "/var/lib/astrbot/config/astrbot_plugin_codex_qq_bridge_config.json",
  "origin": "https://console.example.com",
  "authUrl": "http://127.0.0.1:6185/api/auth/login",
  "nativeProviderId": "production-codex",
  "nativeHarnesses": [],
  "runtimeEnabled": true,
  "port": 6193
}
```

`bridgeDb` must point to the bridge's real ledger. Keep `stateDir` at the sibling `admin-panel` location: the bot also reads its profile handoff there. `origin` is the frontend's exact scheme, host, and port, without a path. A container's loopback address refers to that container; adjust internal endpoints accordingly.

Initialize the existing Codex provider and administrator/public profiles with [`initialize(config, codex_home=...)`](infra/admin_panel/bootstrap.py), using the intended node's Codex configuration directory, then persist the returned configuration. This function imports credentials into the encrypted vault without printing them. It is not an automatic CLI initializer.

Start the API from the repository root, for example on Linux:

```sh
export QQ_PANEL_CONFIG=/etc/qq-agent-admin/config.json
python -m infra.admin_panel.app
```

The API listens on `127.0.0.1:6193` by default. Serve the frontend and proxy **`/admin/api/v1`** on the **same HTTPS origin**. The panel reuses AstrBot administrator authentication and issues its own session with CSRF protection. Vite has no development API proxy configured; use demo mode for a standalone preview or configure a same-origin proxy for integration work.

### 3. Enable additional Harnesses

Follow the [native worker guide](infra/native_harness/README.md) to install the CLIs, configure the broker and task-scoped Unix socket, and connect the bot. Run isolated acceptance tests before adding a Harness to `nativeHarnesses` or enabling an image-capable model.

[`deploy_native_harness.py`](scripts/deploy_native_harness.py) documents the existing deployment's backup, idle checks, acceptance gate, and rollback procedure. Review and adapt its paths before using it elsewhere. It is not a fresh-server installer.

## Verification

From the repository root:

```sh
python -m pip install -r requirements-dev.txt
python scripts/check.py
```

From `web/admin`:

```sh
npm ci
npm run typecheck
npm run build
```

Browser checks live in [`panel-regression.cjs`](web/admin/qa/panel-regression.cjs). With Playwright installed in a test environment and a frontend server running, set `PANEL_URL` to that server and, if necessary, `PLAYWRIGHT_MODULE` to the installed package, then run the script with Node.

The [acceptance record](docs/native-harness-acceptance.md) includes **33 passing Python test files**, a **20-sender / 50-message simulation**, and real Claude Code/DSH runs through the QQ processing code. Integration runs used a **capturing QQ send endpoint**, not delivery to real users. They verify model/tool execution without claiming real QQ delivery coverage.

The 2026-09-22 update adds calendar-driven timetables and bounded recovery from
history-related request validation failures; **34 Python test files pass**.
See [timetable configuration and delivery receipts](docs/timetables.md) (Chinese).

## Repository map

```text
plugin/astrbot_plugin_codex_qq_bridge/     QQ routing, inbox, tasks and scoped tools
infra/admin_panel/                       Management API, provider vault and profiles
infra/native_harness/                    Isolated Claude Code / DSH workers
web/admin/                               React + TypeScript + Vite console
deploy/qq-pc-worker/                      Optional Windows / WSL desktop integration
reference/astrbot_plugin_hapi_connector/  HAPI connector fork
tests/                                  Python regression suite
scripts/                                Export, deployment and acceptance helpers
docs/                                   Architecture decisions and acceptance record
```

## Optional OpenCode model proxy

The server can run opencode-proxy behind a private authenticated endpoint, with a Responses adapter for Codex. It supports model discovery, streaming, namespaced tools and image input while retaining the previous provider for rollback.

See the [deployment guide](deploy/opencode-proxy/README.md) for setup and limitations. On 2026-10-07, MiMo passed real Codex / scoped MCP calls and four-image API input; Muse Spark returned a region restriction on the deployment host. Free quotas and availability remain upstream-controlled. Validation: **35 Python test files and 10 adapter tests passed**.

## Troubleshooting

| Symptom | Check |
|---|---|
| Preview requests login or reports API errors | Use `?mode=demo` for a frontend-only preview; otherwise check the same-origin API proxy |
| A Harness is installed but unavailable | Verify broker connectivity and activation; finding a CLI binary is insufficient |
| Model discovery fails | Check API URL, protocol, credential, and model-list support; use manual entry if the provider has no discovery endpoint |
| A saved profile has not changed a running task | Changes apply on the next turn; inspect the profile's observed runtime status |
| An image task remains incomplete | Check the exact provider/model's image capability and each attachment's receipt |
| A task becomes blocked after restart | Inspect recorded results and tool receipts before resuming; interrupted external operations are not automatically replayed |

## Credentials and licenses

Keep chat records, databases, API keys, SSH keys, `auth.json`, `vault.key`, and runtime connection files out of Git. Provider credentials are encrypted at rest; protect and back up the vault key separately from the database. Expose the console through HTTPS and keep internal tool/broker endpoints private.

The HAPI connector fork retains its **AGPL-3.0** license. QQ Tools, Claude Code, and DSH are separate dependencies with their own terms. This repository does not assign a new license to first-party code. Read [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing.
