#!/usr/bin/env python3
"""Upgrade only the two QQ runners' CLI selection, with drain and rollback.

Run as root on the server: --check (default), then --apply --drain-timeout 180.
No OAuth material, CODEX_HOME, model configuration, QQ task or history is changed.
The installed drain-aware QQ plugin must already be running. Its durable ingress
retains new messages while this script owns deployment-lease.json. Queued QQ
tasks are deliberately excluded from drain, matching inactive(include_queued=False)
in deploy/panel-reliability/deploy.py: they cannot execute until lease release.
Native queued jobs are included because their scheduler is a separate component.

The root-only backup records whether each 90-official-cli.conf originally existed.
Any apply failure restores these files and restarts only after another idle check.
If the lease is lost or unexpected work appears, rollback refuses to stop a runner;
it reports rollback_incomplete rather than killing a live task. No task is replayed.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shlex
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request


DATA = Path('/root/data/plugin_data/astrbot_plugin_codex_qq_bridge')
PLUGIN = Path('/root/data/plugins/astrbot_plugin_codex_qq_bridge')
BRIDGE_CONFIG = Path('/root/data/config/astrbot_plugin_codex_qq_bridge_config.json')
LEASE = DATA / 'admin-panel/deployment-lease.json'
BACKUPS = Path('/root/data/backups')
CLI = Path('/opt/codex-official-cli/node_modules/.bin/codex')
VERSION = '0.162.1'
UNITS = ('hapi-runner.service', 'hapi-runner-public.service')
DROPIN_NAME = '90-official-cli.conf'
LEASE_SECONDS = 180
RENEW_SECONDS = 30


class SafeFailure(Exception):
    """Only constant, credential-free error codes may be used as messages."""


def report(event, **values):
    print(json.dumps({'event': event, **values}, ensure_ascii=False), flush=True)


def command(args, timeout=45):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise SafeFailure('command_unavailable_or_timed_out') from None
    if result.returncode:
        # systemctl and upstream diagnostics can include environment values.
        raise SafeFailure('command_failed')
    return result.stdout.strip()


def show(unit, name):
    return command(['systemctl', 'show', unit, '--property=' + name, '--value'])


def atomic(path, data, mode=0o600, uid=0, gid=0):
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def guard_function():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('qq_upgrade_deployment_guard', PLUGIN / 'deployment_guard.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Fail closed when an older plugin cannot retain new ingress during the lease.
    main_source = (PLUGIN / 'main.py').read_text()
    runtime_source = (PLUGIN / 'bridge_runtime.py').read_text()
    if not all(fragment in main_source for fragment in (
            "self._conversation_state().admit(message_row_id)",
            "'deployment_deferred'", 'if self._deployment_paused():')):
        raise SafeFailure('durable_drain_plugin_required')
    if 'active_deployment_lease' not in runtime_source or 'DeploymentDeferred' not in runtime_source:
        raise SafeFailure('runtime_drain_guard_required')
    return module.active_deployment_lease


class MaintenanceLease:
    def __init__(self, guard):
        self.owner = secrets.token_hex(16)
        self.guard = guard
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.failure = False
        self.thread = None
        self.acquired = False

    def payload(self):
        now = time.time()
        return json.dumps({'owner': self.owner, 'issuedAt': now,
                           'expiresAt': now + LEASE_SECONDS}).encode()

    def acquire(self):
        # Link a complete file atomically, refusing even stale/invalid leases.
        # Never truncate or delete another deployment's lease.
        fd, temporary = tempfile.mkstemp(prefix='.runner-cli-lease.', dir=LEASE.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(self.payload())
                stream.flush()
                os.fsync(stream.fileno())
                os.fchmod(stream.fileno(), 0o600)
            try:
                os.link(temporary, LEASE)
                self.acquired = True
            except FileExistsError:
                raise SafeFailure('another_deployment_lease_exists') from None
        finally:
            os.unlink(temporary)
        self.assert_owned()
        self.thread = threading.Thread(target=self.renew_loop, name='qq-cli-lease', daemon=True)
        self.thread.start()

    def assert_owned(self):
        value = self.guard(DATA / 'bridge.db')
        if self.failure or not value or value.get('owner') != self.owner:
            raise SafeFailure('maintenance_lease_lost')

    def renew_loop(self):
        while not self.stop.wait(RENEW_SECONDS):
            try:
                with self.lock:
                    self.assert_owned()
                    atomic(LEASE, self.payload())
                    self.assert_owned()
            except BaseException:
                self.failure = True
                return

    def release(self):
        if not self.acquired:
            return
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=5)
        with self.lock:
            try:
                if json.loads(LEASE.read_text()).get('owner') == self.owner:
                    LEASE.unlink()
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError):
                report('lease_release_unconfirmed')


def process_environment(unit):
    if show(unit, 'ActiveState') != 'active':
        raise SafeFailure('runner_not_active')
    pid = int(show(unit, 'MainPID'))
    if pid <= 1:
        raise SafeFailure('runner_pid_invalid')
    fields = (Path('/proc') / str(pid) / 'environ').read_bytes().split(b'\0')
    env = {}
    for field in fields:
        key, separator, value = field.partition(b'=')
        if separator and key in (b'PATH', b'CODEX_HOME', b'HAPI_CODEX_APP_SERVER_BIN'):
            env[key.decode()] = value.decode()
    if not env.get('PATH') or not env.get('CODEX_HOME'):
        raise SafeFailure('runner_environment_incomplete')
    return pid, env


def unit_environment(unit):
    # Values are checked in memory and never printed.
    return dict(item.split('=', 1) for item in shlex.split(show(unit, 'Environment')) if '=' in item)


def check_cli(public_pid):
    expected = 'codex-cli ' + VERSION
    if command([str(CLI), '--version'], timeout=15) != expected:
        raise SafeFailure('isolated_cli_version_mismatch')
    value = command(['nsenter', '-t', str(public_pid), '-m', '--', 'runuser', '-u', 'qqcodex',
                     '--', str(CLI), '--version'], timeout=15)
    if value != expected:
        raise SafeFailure('public_cli_version_mismatch')


def read_json(url, token=None, payload=None, timeout=10):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(url, headers=headers,
                                     data=None if payload is None else json.dumps(payload).encode())
    # HAPI is local. Ignore unrelated proxy environment variables; never leak its
    # service credential to a configured external HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


class HapiStatus:
    def __init__(self):
        config = json.loads(BRIDGE_CONFIG.read_text())
        self.connections = []
        self.machine_ids = {}
        for scope, endpoint_key, token_key, host in (
                ('admin', 'hapi_endpoint', 'access_token', 'server-admin'),
                ('public', 'public_hapi_endpoint', 'public_access_token', 'qq-public')):
            endpoint = config[endpoint_key].rstrip('/')
            # This script is specific to the audited host's private HAPI hubs.
            if endpoint not in ('http://172.21.0.1:3006', 'http://172.21.0.1:3007'):
                raise SafeFailure('unexpected_hapi_endpoint')
            auth = read_json(endpoint + '/api/auth', payload={'accessToken': config[token_key]})
            self.connections.append((scope, endpoint, auth['token'], host))

    def busy(self, require_machines=True, deadline=None):
        def fetch(url, token):
            remaining = 10 if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                raise SafeFailure('drain_timed_out_without_stopping_tasks')
            return read_json(url, token, timeout=min(10, remaining))

        busy = 0
        for scope, endpoint, token, host in self.connections:
            machines = fetch(endpoint + '/api/machines', token).get('machines', [])
            relevant = {m['id'] for m in machines if (m.get('metadata') or {}).get('host') == host}
            if require_machines and not any(m.get('active') and m['id'] in relevant for m in machines):
                raise SafeFailure('runner_machine_not_online')
            # Retain identity across a failed restart/offline machine response.
            # An empty fresh machine list must not hide a previously busy session.
            self.machine_ids.setdefault(scope, set()).update(relevant)
            relevant = self.machine_ids[scope]
            sessions = fetch(endpoint + '/api/sessions', token).get('sessions', [])
            for session in sessions:
                if not session.get('active'):
                    continue
                detail = fetch(endpoint + '/api/sessions/' + session['id'], token)
                detail = detail.get('session', detail)
                machine_id = (detail.get('metadata') or {}).get('machineId')
                if not machine_id:
                    raise SafeFailure('active_session_machine_unknown')
                if machine_id not in relevant:
                    continue
                # Unknown thinking state is busy, never assumed idle.
                busy += int(detail.get('thinking') is not False or
                            bool((detail.get('agentState') or {}).get('requests')))
        return busy


def inactive_counts():
    # Read-only connections: no migrations, writes, task cleanup or replay.
    with sqlite3.connect('file:' + str(DATA / 'bridge.db') + '?mode=ro', uri=True) as db:
        tokens = db.execute('SELECT count(*) FROM context_tokens WHERE expires_at>?',
                            (time.time(),)).fetchone()[0]
        # Durable QQ queued work waits behind our lease; requiring zero queued
        # items would deadlock maintenance whenever a new message arrives.
        tasks = db.execute("SELECT count(*) FROM tracked_tasks WHERE status IN ('running','recovering')").fetchone()[0]
    native = json.loads(Path('/etc/qq-agent-native/config.json').read_text())
    jobs = Path(native['jobsDir']) / 'jobs.db'
    native_busy = 0
    if jobs.exists():
        with sqlite3.connect('file:' + str(jobs) + '?mode=ro', uri=True) as db:
            native_busy = db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
    return {'contextTokens': tokens, 'runningTasks': tasks, 'nativeJobs': native_busy}


def wait_idle(lease, hapi, timeout, require_machines=True):
    deadline = time.monotonic() + timeout
    while True:
        lease.assert_owned()
        counts = inactive_counts()
        counts['busyHapiSessions'] = hapi.busy(require_machines=require_machines, deadline=deadline)
        lease.assert_owned()
        if not any(counts.values()):
            return
        if time.monotonic() >= deadline:
            raise SafeFailure('drain_timed_out_without_stopping_tasks')
        report('waiting_for_idle', **counts)
        time.sleep(min(2, max(0, deadline - time.monotonic())))


def dropin(unit):
    return Path('/etc/systemd/system') / (unit + '.d') / DROPIN_NAME


def save_backups(environments):
    folder = BACKUPS / ('qq-runner-cli-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(4))
    folder.mkdir(mode=0o700)
    records = {}
    for index, unit in enumerate(UNITS):
        path = dropin(unit)
        record = {'exists': path.exists(), 'originalEnvironment': environments[unit]}
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SafeFailure('dropin_must_be_regular_file')
        if path.exists():
            info = path.stat()
            content = path.read_bytes()
            name = str(index) + '.conf'
            atomic(folder / name, content)
            record.update(saved=name, mode=stat.S_IMODE(info.st_mode), uid=info.st_uid,
                          gid=info.st_gid, sha256=hashlib.sha256(content).hexdigest())
        records[unit] = record
    atomic(folder / 'manifest.json', json.dumps(records, indent=2).encode())
    return folder, records


def quote_environment(value):
    if any(char in value for char in '\n\r\0'):
        raise SafeFailure('invalid_environment_value')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def new_path(old):
    prefix = str(CLI.parent)
    return old if old.split(':', 1)[0] == prefix else prefix + ':' + old


def write_dropins(environments):
    for unit in UNITS:
        path = dropin(unit)
        path.parent.mkdir(mode=0o755, exist_ok=True)
        content = '[Service]\nEnvironment=' + quote_environment('HAPI_CODEX_APP_SERVER_BIN=' + str(CLI)) + '\n'
        content += 'Environment=' + quote_environment('PATH=' + new_path(environments[unit]['PATH'])) + '\n'
        atomic(path, content.encode(), mode=0o644)


def restore_dropins(folder, records):
    for unit, record in records.items():
        path = dropin(unit)
        if record['exists']:
            content = (folder / record['saved']).read_bytes()
            if hashlib.sha256(content).hexdigest() != record['sha256']:
                raise SafeFailure('backup_digest_mismatch')
            atomic(path, content, record['mode'], record['uid'], record['gid'])
        else:
            path.unlink(missing_ok=True)


def verify(environments, hapi, upgraded=True):
    deadline = time.monotonic() + 45
    while True:
        try:
            current = {}
            for unit in UNITS:
                pid, env = process_environment(unit)
                current[unit] = (pid, env)
                expected = dict(environments[unit])
                if upgraded:
                    expected['HAPI_CODEX_APP_SERVER_BIN'] = str(CLI)
                    expected['PATH'] = new_path(expected['PATH'])
                effective = unit_environment(unit)
                for key in ('CODEX_HOME', 'PATH', 'HAPI_CODEX_APP_SERVER_BIN'):
                    if env.get(key) != expected.get(key) or effective.get(key) != expected.get(key):
                        raise SafeFailure('runner_environment_verification_failed')
            check_cli(current[UNITS[1]][0])
            if hapi.busy(deadline=deadline):
                raise SafeFailure('unexpected_work_during_maintenance')
            return
        except Exception:
            if time.monotonic() >= deadline:
                raise SafeFailure('runner_verification_failed') from None
            time.sleep(2)


def interrupted(signum, frame):
    raise SafeFailure('interrupted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument('--apply', action='store_true', help='Drain and upgrade; default is read-only checking.')
    choice.add_argument('--check', action='store_true', help='Read-only preflight, without acquiring a lease.')
    parser.add_argument('--drain-timeout', type=int, default=180, help='Maximum seconds to wait for idle, 1-1800.')
    args = parser.parse_args()
    if not 1 <= args.drain_timeout <= 1800:
        parser.error('--drain-timeout must be between 1 and 1800')
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        raise SafeFailure('linux_root_required')
    os.umask(0o077)
    guard = guard_function()
    environments = {unit: process_environment(unit)[1] for unit in UNITS}
    check_cli(process_environment(UNITS[1])[0])
    hapi = HapiStatus()
    counts = inactive_counts()
    counts['busyHapiSessions'] = hapi.busy()
    report('preflight', cliVersion=VERSION, **counts, existingLease=LEASE.exists())
    if not args.apply:
        return 0
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    lease = MaintenanceLease(guard)
    changed = False
    folder = records = None
    try:
        lease.acquire()
        wait_idle(lease, hapi, args.drain_timeout)
        # Refresh the environment under the lease; never preserve a stale PATH.
        environments = {unit: process_environment(unit)[1] for unit in UNITS}
        folder, records = save_backups(environments)
        report('backup_created', path=str(folder))
        lease.assert_owned()
        changed = True  # Covers a partial write of either drop-in.
        write_dropins(environments)
        command(['systemctl', 'daemon-reload'])
        wait_idle(lease, hapi, args.drain_timeout)
        lease.assert_owned()
        command(['systemctl', 'restart', *UNITS], timeout=90)
        verify(environments, hapi)
        lease.assert_owned()
        report('upgrade_verified', cliVersion=VERSION, codexHomeUnchanged=True, backup=str(folder))
        return 0
    except BaseException:
        if changed:
            try:
                restore_dropins(folder, records)
                command(['systemctl', 'daemon-reload'])
                # A failed start may leave a machine offline. Session state must
                # still be queryable and idle; no assumption permits killing work.
                wait_idle(lease, hapi, args.drain_timeout, require_machines=False)
                lease.assert_owned()
                command(['systemctl', 'restart', *UNITS], timeout=90)
                verify(environments, hapi, upgraded=False)
                report('rollback_verified', backup=str(folder))
            except BaseException as rollback_error:
                report('rollback_incomplete', errorType=type(rollback_error).__name__, backup=str(folder))
        raise
    finally:
        lease.release()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SafeFailure as error:
        report('failed', reason=str(error))
        raise SystemExit(1)
    except Exception as error:
        report('failed', errorType=type(error).__name__)
        raise SystemExit(1)
