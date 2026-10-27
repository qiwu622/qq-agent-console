"""Bounded recovery for a hung QQ gateway, never task or message replay."""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


def decide(previous, *, healthy, active, now, online=None):
    state = dict(previous)
    state['observedAt'] = now
    state['accountOnline'] = online
    if online is True:
        state.pop('offlineRestartAttempted', None)
    account_offline = healthy and online is False
    if account_offline:
        healthy = False
    state['restarts'] = [float(t) for t in previous.get('restarts', []) if now - float(t) < 21600]
    state['failures'] = 0 if healthy or not active else int(previous.get('failures', 0)) + 1
    state['reason'] = 'healthy' if healthy else 'service_stopped' if not active else 'probe_failed'
    if healthy or not active or state['failures'] < 3:
        if account_offline:
            state['reason'] = 'account_offline'
            if state.get('offlineRestartAttempted'):
                state['reason'] = 'login_required'
        return state, False
    if account_offline and state.get('offlineRestartAttempted'):
        state['reason'] = 'login_required'
        return state, False
    if len(state['restarts']) >= 3:
        state['reason'] = 'restart_budget_exhausted'
        return state, False
    if state['restarts'] and now - state['restarts'][-1] < 900:
        state['reason'] = 'restart_cooldown'
        return state, False
    state['restarts'].append(now)
    state['failures'] = 0
    state['reason'] = 'restart_requested'
    if account_offline:
        state['offlineRestartAttempted'] = True
        state['reason'] = 'account_reconnect_requested'
    return state, True


def probe_account(config, opener):
    """Read authenticated OneBot status; never send a QQ message or login secret."""
    settings = config.get('health', {})
    try:
        connection = json.loads((Path(config['stateDir']) / 'health-connection.json').read_text())
        token = connection['token']
        expected = str(settings.get('expectedAccount') or '')
        if not expected or not token:
            return None
        request = urllib.request.Request(settings['bridgeUrl'].rstrip('/')+'/internal/transport-health',
                                         headers={'Authorization': 'Bearer '+token})
        with opener.open(request, timeout=4) as response:
            data = json.load(response)
        if data.get('connected') is True and str(data.get('accountId') or '') == expected:
            value = data.get('online')
            return value if isinstance(value, bool) else None
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        pass
    return None


def main():
    import fcntl
    config = json.loads(Path(os.environ.get('QQ_PANEL_CONFIG', '/etc/qq-agent-admin/config.json')).read_text())
    settings = config.get('health', {})
    if not settings.get('gatewayWatchdogEnabled'):
        return
    # Unit is administrator-installed configuration, never model-controlled input.
    unit = settings.get('gatewayUnit', '')
    if not unit.startswith('nc_') or not unit.endswith('.service') or not unit[3:-8].isdigit():
        raise ValueError('Gateway unit must be nc_<account>.service')
    path = Path(config['stateDir']) / 'gateway-watchdog.json'
    lock_path = path.with_suffix('.lock')
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            previous = json.loads(path.read_text())
        except (OSError, ValueError):
            previous = {}
        active = subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=5).returncode == 0
        healthy = False
        if active:
            try:
                with urllib.request.urlopen(settings['napcatUrl'].rstrip('/')+'/', timeout=4) as response:
                    healthy = response.status == 200 and bool(response.read(512))
            except (OSError, urllib.error.URLError):
                pass
        online = probe_account(config, urllib.request.build_opener(urllib.request.ProxyHandler({}))) if active else None
        state, restart = decide(previous, healthy=healthy, online=online, active=active, now=time.time())
        if healthy and active and online is None and settings.get('bridgeUrl'):
            state['reason'] = 'account_unconfirmed'
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(state)); tmp.chmod(0o600); os.replace(tmp, path)
        # Save intent before requesting recovery; an uncertain result is not retried immediately.
        if restart:
            result = subprocess.run(['systemctl', 'restart', '--no-block', unit], timeout=8, capture_output=True)
            print('gateway recovery requested' if result.returncode == 0 else 'gateway recovery unconfirmed')
        elif state['reason'] in ('restart_budget_exhausted', 'probe_failed'):
            print('gateway health:', state['reason'])


if __name__ == '__main__': main()
