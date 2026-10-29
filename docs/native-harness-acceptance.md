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

Native workers now publish accepted readiness with `insertion_mode=tool_boundary`.
They do not implement the HAPI/Codex active-turn steer RPC. When a QQ tool returns,
new messages or cancellations in that window produce a bounded `live_conversation`
notice alongside the original tool result. The worker should read the inbox and
reply before starting another long tool. A notice never marks messages consumed
or proves cancellation finished. Unread late messages remain available after the
turn ends. See [the scoped iteration record](iterations/2026-10-29-execution-delivery.md)
for tests and limits; this update did not repeat real model acceptance calls.
