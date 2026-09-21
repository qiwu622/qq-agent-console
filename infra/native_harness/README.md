# Native QQ Harness workers

Target versions: Claude Code 2.1.161+ (requires `--bare`, `--effort` and stream JSON),
DeepSeek Harness `0.1.0-rc.8`, Node 22+ and Linux systemd with `DynamicUser` and
`LoadCredential` support. Install DSH in its own prefix; do not reuse an interactive
user's DSH profile or plugins. Copy the supplied `runtime/package.json` and
`runtime/package-lock.json` into `/opt/qq-native`, then run
`npm ci --prefix /opt/qq-native --legacy-peer-deps --ignore-scripts --omit=dev`.
The lock includes DSH's required peer packages explicitly; installing only the
CLI with `--legacy-peer-deps` omits required Cordis services.
The worker uses no native shell/PTY tools. Test your pinned dependency graph before
publishing an adapter as ready.

The broker's configuration is a root-owned mode-0600 JSON file:

```json
{
  "host": "127.0.0.1",
  "port": 6194,
  "token": "REPLACE_WITH_RANDOM_SERVICE_CREDENTIAL",
  "stateDir": "/var/lib/qq-agent/admin-panel",
  "bridgeDb": "/var/lib/qq-agent/bridge.db",
  "bridgeConfig": "/etc/qq-agent/bridge.json",
  "jobsDir": "/var/lib/qq-agent/native-jobs",
  "claude": "/usr/bin/claude",
  "node": "/usr/bin/node",
  "dsh": "/opt/qq-native/node_modules/@deepseek-ai/dsh/lib/bin.js",
  "mcp": "/opt/qq-agent/infra/qq-context-mcp.py",
  "contextSocket": "/run/qq-context/context.sock",
  "verifiedImageModels": {}
}
```

Use the same canonical bridge DB and encrypted panel state as the panel. Run
`python -m infra.native_harness.service` from the installed source root with
`QQ_NATIVE_CONFIG` pointing at this file. The broker needs permission to start
systemd transient units and read the vault; model processes always run under a
dynamic UID. The socket group is `qqcodex`. Worker code and executables must be
readable outside `/root`. Keep port 6194 on loopback or a private container-host
interface; never expose it through the public reverse proxy.

Write `admin-panel/native-connection.json` beside the runtime profile handoff:

```json
{"endpoint":"http://127.0.0.1:6194","token":"REPLACE_WITH_SAME_SERVICE_CREDENTIAL"}
```

For a containerized bot, the endpoint must be reachable from the bot container,
and `bridgeDb` in the broker must point to its host-side bind mount. Set the panel
configuration's `nativeHarnesses` to the identifiers whose acceptance tests pass:
`claude-code`, `deepseek-harness`. The frontend checks the authenticated broker's
health. Profiles are immutable during each execution; switch between them only
at the next turn. Switching Harness does not migrate native CLI sessions; the
canonical QQ task/history ledger provides conversation continuity.

Claude Code accepts Anthropic-protocol providers. DSH accepts a DeepSeek-compatible
Chat Completions provider, including its thinking fields. Saving an OpenAI-compatible
provider does not prove that every such provider implements the DeepSeek extensions.
Reasoning levels: Claude Code `low/medium/high/xhigh/max`; DSH `low/high/max` or
disabled thinking. The original Codex provider behavior remains unchanged.

Image input is opt-in per exact provider and model. First run a four-image test
in an isolated ledger, then add `{ "provider-id": ["verified-model-id"] }` to
`verifiedImageModels`. An unverified route refuses image receipts and leaves the
task incomplete. Do not infer image support from a model's name or a base64 string.

Each request requires both the private service credential and an active QQ token
bound to the same window. Administrator scope additionally requires the configured
administrator's private window. The worker receives only that scoped token.
Native tools cannot execute shell commands or read the host filesystem. Broker
restarts stop surviving units and mark old jobs blocked; they never replay them.
Transport errors do not count as completion. Requests are idempotent by ID and
content, and cancellation stops the unit's process tree.

The existing inbox, follow-up watches, ownership checks, operation receipts and
QQ outbox remain authoritative. New arrivals are polled at tool checkpoints;
unread messages at termination remain for another round. One correction pass can
read existing records and send missing replies, with external writes disabled.
Generated file export from native temporary directories is not yet a capability;
existing QQ platform tools that directly send approved attachments remain usable.
