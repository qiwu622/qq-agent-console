# Native Harness acceptance — 2026-09-21

The installed QQ message processing code was exercised inside AstrBot, using an
isolated SQLite ledger, task-scoped MCP service, real CLI workers and real model
endpoints. QQ sending was replaced with a capturing sink: no acceptance message
was sent to a real account or group.

| Route | Private conversation | Four interleaved senders | Four separate images |
|---|---|---|---|
| Claude Code 2.1.161 / glm-5.3-flash / Anthropic protocol | Passed | Passed; four attributed replies and completed tasks | Passed; four image receipts and answers 7,15,13,4 |
| DSH 0.1.0-rc.8 / deepseek-v4-pro | Passed | Passed; four attributed replies and completed tasks | Not supported by the tested route; disabled in production |

All 33 Python test files passed, including the existing 20-sender/50-message
simulation. Native broker regressions cover scoped authentication, stale profiles,
request deduplication, cancellation, restart without replay, terminal/model
confirmation, process isolation, inaccessible images, orphan cleanup and late
cancellation during terminal cleanup. These tests do not prove real QQ delivery.

DSH required two adapter fixes: Cordis `name` is a patch match guard, so the
default runner must be disabled and a separate QQ runner inserted; Agent setup
must not return the model-selection object as a commit transaction. Required
peer dependencies are pinned in `infra/native_harness/runtime/package-lock.json`.

The release preserves the existing Codex defaults. Native workers provide chat
and task-authorized QQ tools. Direct host shell/filesystem access and generated
file export from native temporary directories are not enabled. Image capability
is accepted only for an explicitly tested provider/model pair.

Deployment backs up changed code/config and both databases, checks that reviewed
production files have not changed, and refuses to start while task credentials
remain active. Rollback restores code/config while retaining task records.
`verify_native_deployment.py` checks the authenticated API and candidate profiles
without switching production defaults. `verify_panel_runtime.py` performs a
disposable real Codex turn with QQ sending disabled.

## October 29 live-input contract

Native workers advertise `native-steer-v1` and publish `insertion_mode=native_steer`.
Claude Code uses acknowledged streaming input; DSH uses `agent.steer()` and durable
user-message events. Inputs are bound to one running job and QQ window, with
idempotent submission, persisted receipts and no replay of uncertain writes.
Older brokers retain the `tool_boundary` compatibility path. The bounded
`live_conversation` hint remains available, but does not mark input consumed.

Real installed CLIs in systemd sandboxes passed thinking-time and tool-time input,
deduplication, complete output and terminal-race checks against local fixture model
endpoints. No upstream model calls or QQ sends were made. See [native steering
acceptance](iterations/2026-10-29-native-steering.md) and the reproducible
`scripts/verify_native_steering.py` for evidence and boundaries.
