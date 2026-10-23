# Desktop monitoring recovery — 2026-10-23

## Confirmed cause

The installed desktop app logs its tools endpoint as `codex-app-tools-<UUID>`.
The bridge accepted only the former `codex-browser-use-<UUID>` prefix. Its
HTTP health endpoint remained healthy while real reads returned
`Codex desktop app is not connected`, `status_known=false`, and history-only
state. A server-side status read also timed out during network instability.

The discovery regex now accepts both app-tools and the legacy prefix. Log
discovery still requires the `dynamic_app_tools_listening` event, so the
separate browser automation pipe is not selected.

## Verification and deployment

- Added two regression cases for current log discovery and inherited pipe names;
  both failed before the fix. Existing legacy discovery coverage remains.
- All 98 `test_desktop*.py` tests passed after the fix.
- A candidate read through the real native pipe reported the active desktop turn.
- Patched only the pipe matcher in the installed bridge and restarted only the
  `QQ Codex Desktop Bridge` scheduled task. Codex itself was not restarted.
- Local thread list identified two active conversations. Local status changed
  from unknown/history-only to known/desktop-app.
- From the actual AstrBot container, thread listing and two status reads passed;
  status reads took 0.76 and 0.70 seconds, with an active, known desktop turn.
- Server evidence: `/root/qq-monitor-recovery-20261023/acceptance.json`.
- Installed backup:
  `D:\Downloads\qq-codex-bridge\backups\monitor-pipe-20261023-123924\desktop_codex_bridge.py`.

Rollback: restore that bridge file and restart its scheduled task. Do not restore
task databases or restart the desktop app. The maintenance worktree received the
same minimal patch and test additions; unrelated edits were preserved.

## Separate findings and limits

WSL tunnel logs recorded broken SSH connections, route changes, and temporary
remote-port collisions earlier in the session. These are separate from the
deterministic pipe-name incompatibility. The tunnel's systemd restart counter
remained at 20 from 12:33 through the final check around 12:43 Beijing time.
Public HAPI health probes still intermittently timed out; the existing supervisor
preserves the desktop tunnel during those failures. No broader network repair is
claimed from this successful monitoring check.

The four persisted monitoring registrations are already terminal: three completed,
one expired. They were not silently reactivated or extended. Connectivity recovery
does not mean a new continuous watch has been registered. No QQ test messages,
thread messages, model calls, or historical operations were sent or replayed.
