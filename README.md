# QQ Agent Console

**Run agent tasks from QQ. Manage conversations, models, and execution from one console.**

**English** · [简体中文](README.zh-CN.md)

QQ Agent Console connects QQ group chats and private messages to agent runtimes, with a web console for following tasks and configuring how they run. It combines an AstrBot bridge, a persistent task ledger, a management API, and a React frontend.

Send a request in QQ, add images or follow-up instructions while it runs, and inspect its progress in the console. Model providers, selected models, and agent runtimes—called **Harnesses**—are configured separately. The current adapters are **Codex**, **Claude Code**, and **DeepSeek Harness (DSH)**.

> **Project status:** an integrated, self-hosted QQ Agent system. A new [standalone host (preview)](docs/standalone.md) connects directly to OneBot without installing AstrBot; the existing AstrBot plugin remains an optional entrypoint. Both share conversation, live insertion, memory and delivery logic, and require a QQ client, model API and execution service. New instances have an initialization CLI; legacy deployment scripts still contain machine-specific assumptions.

[Preview locally](#preview-locally) · [Features](#features) · [Harness support](#harness-support) · [Deployment](#deployment) · [Verification](#verification)

## Follow one task from QQ to delivery

Illustrative example using a group request to summarize an attachment.

| In the QQ group | What to check |
| --- | --- |
| A member sends the request and a file. | The inbox records the message, attachment and sender before a harness runs. |
| The same member adds a correction while the task runs. | A follow-up watch can collect the correction for the running task. |
| The member checks `/bot task <id>` after execution. | Check the saved task outcome and the final QQ delivery receipt separately. |

## Features

### Conversations that can continue while an agent works

- **Persistent inbox:** messages and attachments are recorded before execution. A group can add requests while a task is running.
- **Attributed replies:** requests, attachments, permissions, and replies stay associated with their sender and original message.
- **Follow-up collection:** an agent can use `qq_watch_followups` to collect more messages from the same sender, including images without another mention. By default, a watch lasts up to five minutes or twelve messages and can collect messages that arrived before it opened.
- **Separate execution lanes:** administrator and public tasks each have an execution slot, so a long group task does not occupy the administrator slot.
- **Explicit outcomes:** progress, requests for input, blocked tasks, and final results are distinct. Sending text or losing a connection does not by itself complete a task.
- **Immediate task queries:** `/bot help`, `/bot mine`, and `/bot task <id>` read saved task state without waiting for the execution slot or consuming follow-up collection capacity. Task completion and the final QQ delivery receipt are shown separately. [Chat commands (Chinese)](docs/chat-commands.md)

### Searchable memory and attachment retention

Each group or private conversation has scoped memory: recent messages, older excerpts, relevant history, and explicitly saved facts. Agents can use `qq_memory_search` and `qq_memory_read` to follow sources, or exclude a user's own sources when explicitly asked to forget. Local extractive compression requires no additional model calls. Casual chat remains auditable without appearing as work in task lists. [Design and boundaries](docs/adr/0002-conversation-memory.md)

QQ attachment links are archived in the background when possible. Saved copies remain readable with fresh session credentials after the original link expires, and receiving another file does not delete older copies. The per-file storage limit is 100MiB; archiving stops below 1GiB free disk space and records failures. Previously lost files are not automatically recovered. Model processing has separate limits: the current HAPI automatic upload endpoint still caps files at 50MiB. [Validation and boundaries](docs/iterations/attachment-size-100m.md)

### A console for operating the bot

The interface defaults to **light mode**, with an optional **cyberpunk dark mode**. Content and navigation scroll independently while the header stays in place. Small-screen dialogs keep their controls reachable, and task filters survive navigation and refresh.

| Page | What it provides |
|---|---|
| Workbench | Unfinished tasks including waiting and blocked work, attention items, and independently checked health |
| Tasks | Task state, progress, results, attachments, observed execution timings, and available task actions |
| Conversations | Group and private conversation records linked to tasks |
| Devices & Nodes | Execution nodes, registered Codex desktop monitors, and continuation/notification receipts |
| Models & Harness | Provider connections, model discovery, capability checks, and versioned administrator/public profiles |
| Memory & Docs | Scoped information, versioned editing, and create/update/delete receipt recovery after disconnects |
| System & Audit | QQ login and QR recovery, component checks, diagnostics, and management audit records |

QQ login, the OneBot message connection, and the desktop bridge are checked separately and carry their observation time. An unknown or offline connection is not shown as healthy merely because a process exists. When the configured QQ login integration requires authentication, administrators can view or refresh its QR code in the panel; an existing offline session is not automatically replaced with a new account.

Task details distinguish queueing, preparation, execution, first observed output, and QQ delivery when those events were recorded. Missing measurements remain unknown, and shared group turns are identified. First observed output is not a first-token measurement; executor submissions are not a model API call count.

Task lists, open task details, and model acknowledgements refresh automatically while the page is visible. A temporary refresh failure retains the last data, and model drafts remain untouched. Delivery requires the final reply's verified message receipt; a progress message cannot mark a task as delivered. Failure explanations distinguish stream interruptions, limits, authentication problems, and stalled execution. Model profiles show the last acknowledged version and time rather than claiming that a session is still running.

The workbench and device page refresh every fifteen seconds while visible, with a manual refresh option. Failed reads retain previous records and their refresh time, with an explicit unverified-state warning. A thirty-second read timeout releases the refresh control. Task totals are separate from the displayed sample, and the unfinished-task link keeps the corresponding filter.

### Everyday chat controls

Mention the bot in groups; send commands directly in private chats. Status queries do not invoke a model or consume pending questions, approvals, or follow-up collection capacity.

| Input | Behavior |
|---|---|
| `/bot help` | List supported commands |
| `/bot mine` / `/bot recent 2` | Find your unfinished tasks in this window or page through recent records |
| `/bot task <id>` | Inspect progress, results, and the final QQ delivery receipt separately |
| `/bot model` | Read the new-turn configuration and latest executor acknowledgement |
| `继续任务 <id> <additional instructions>` | Continue your specified unfinished goal without guessing between multiple tasks |
| `新任务：<goal>` | Start a new goal without resetting other group members' context |
| `/bot watch-status` / `/bot watch-stop` | Inspect or stop registered desktop monitors, in administrator private chat |
| `/bot timetable` | Inspect today's timetable scheduling, background worker, and delivery receipt, in administrator private chat |

Desktop monitoring requires named conversations; network-failure continuation requires a separate opt-in. The computer must confirm that the same turn failed because of a network error, with no active turn or pending approval. Each registration allows at most three continuations, at least one minute apart. Disconnection alone, normal completion, or a user stop does not trigger continuation; unknown receipts are not retried. Monitoring requests temporary display wakefulness and releases it after all monitors end. Display-lease telemetry is not yet connected to the panel and remains unknown.

Timetable queries do not send or replay a timetable or expose its configuration to a group. A receipt for a previous destination does not confirm delivery to the current destination. See [chat controls](docs/chat-commands.md) and [timetable configuration](docs/timetables.md) (Chinese).

### Providers, models, and Harnesses are separate

| Concept | Configures |
|---|---|
| **Provider** | Website URL, API base URL, protocol, and credential |
| **Model** | The model ID fetched from the provider or entered manually |
| **Harness** | The runtime that manages a turn and invokes tools |
| **Execution profile** | A provider + model + Harness + reasoning setting for administrator or public tasks |

In **Models & Harness**, add a provider, test model discovery, select a returned model ID or enter one manually, then save a compatible execution profile. A website address is informational; discovery connects to the provider's **API**, not a scraped webpage.

Discovery supports OpenAI-compatible, Anthropic, and Gemini model-list endpoints. Custom protocols require manual model IDs. Discovery support does **not** imply that a Harness supports that provider.

Before selecting a new combination, the panel runs separate **text, tool-call round-trip, and four-image checks** against the corresponding inference endpoint. Text and tools must pass; image results are shown separately and a failed image check does not imply vision support. Tests use synthetic inputs, without QQ history or executable QQ tools. An **endpoint capability check is not a live Harness acceptance test**: the profile's execution acknowledgement identifies what an actual task used.

Changes apply to **new turns**, while running turns retain their original configuration. For Codex, an immutable Responses route records the provider, model, and credential snapshot for each selected configuration. Profile history can restore an earlier version for subsequent turns without replaying tasks. See [model validation and provider switching](docs/provider-switching.md) for installation, supported protocols, and recovery boundaries.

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
    HAPI --> Relay[Immutable Responses relay]
    Relay --> Upstream[Responses model endpoint]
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

This table describes the current adapter boundaries and earlier recorded acceptance runs. Claude Code and DSH results below come from **2026-09-21**; they do not establish compatibility with every upstream model or validate a later deployment.

| Harness | Provider requirement | Verified behavior | Current boundary |
|---|---|---|---|
| **Codex** | An OpenAI-compatible Responses endpoint through the QQ-only immutable relay | Existing QQ execution chain and model/reasoning confirmation; relay implementation and regression coverage are included | The relay must be installed first. A model list or Chat Completions endpoint alone is insufficient; verify the actual provider/Harness combination before rollout |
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

To switch Codex between providers from the panel, deploy the dedicated [Responses relay and versioned profile handoff](docs/provider-switching.md). Installing the panel alone does not enable that route. QQ login and component probes also need their internal endpoints configured; missing integrations remain explicitly unknown or unconfigured.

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

**2026-10-13 acceptance:** 140 unified plugin checks, 85 management API checks, and 126 complete browser regression cases passed. After refining the timeout scenario, the 12 relevant browser checks passed again, together with type checking and the production build. Coverage includes chat ownership, queries and continuation, monitor recovery, timetable receipts, and page refresh. Tests use isolated databases and simulated QQ senders, with no QQ test messages or historical task replay. Releases, backups, rollback commands, and evidence are recorded in the [six-hour iteration log](docs/iterations/2026-10-13-six-hours.md).

The **2026-10-12 update passed 45 browser regression cases**, 47 Python test files, and its production build. Coverage includes desktop/mobile scrolling, both themes, modal controls, filters and browser history, offline health presentation, failed capability checks blocking profile changes, versioned restoration, expired QR handling, background polling, transient refresh failures, and draft preservation. Browser tests use local fixtures and intercepted API responses; they do **not** establish production QQ delivery. Six isolated acceptance cases also passed against the actual administrator and public MiMo executors without sending QQ messages. See the [iteration record](deploy/panel-reliability/iteration-20261012.md) for scope and deployment checks.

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
| Services are running but QQ does not reply | Check QQ account login and the OneBot acknowledgement separately; use the configured QR recovery view only when login is required |
| Model discovery fails | Check API URL, protocol, credential, and model-list support; use manual entry if the provider has no discovery endpoint |
| A discovered model cannot be selected | Inspect the text/tool/image validation results and Harness protocol restrictions; discovery alone is insufficient |
| A saved profile has not changed a running task | Changes apply on the next turn; inspect the profile's observed runtime status |
| An image task remains incomplete | Check the exact provider/model's image capability and each attachment's receipt |
| A task becomes blocked after restart | Inspect recorded results and tool receipts before resuming; interrupted external operations are not automatically replayed |

## Credentials and licenses

Keep chat records, databases, API keys, SSH keys, `auth.json`, `vault.key`, and runtime connection files out of Git. Provider credentials are encrypted at rest; protect and back up the vault key separately from the database. Expose the console through HTTPS and keep internal tool/broker endpoints private.

The HAPI connector fork retains its **AGPL-3.0** license. QQ Tools, Claude Code, and DSH are separate dependencies with their own terms. This repository does not assign a new license to first-party code. Read [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing.
