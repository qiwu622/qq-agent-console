import sys
import unittest
import io
import json
import tempfile
from unittest.mock import Mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra.qq_gateway_watchdog import decide, probe_account


class WatchdogTests(unittest.TestCase):
    def test_account_probe_checks_identity_and_uses_only_readonly_status(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/'health-connection.json').write_text(json.dumps({'token':'operator-secret'}))
            config={'stateDir':folder,'health':{'bridgeUrl':'http://bridge','expectedAccount':'123'}}
            for data,expected in [({'connected':True,'accountId':'123','online':False},False),
                                  ({'connected':True,'accountId':'123','online':True},True),
                                  ({'connected':True,'accountId':'456','online':True},None),
                                  ({'connected':False},None)]:
                opener=Mock();opener.open.return_value=io.BytesIO(json.dumps(data).encode())
                self.assertIs(probe_account(config,opener),expected)
                request=opener.open.call_args.args[0]
                self.assertEqual(request.get_method(),'GET')
                self.assertEqual(request.full_url,'http://bridge/internal/transport-health')
                self.assertNotIn('operator-secret',request.full_url)

    def test_responsive_webui_does_not_hide_offline_account(self):
        state = {}
        for now in (1000, 1060, 1120):
            state, restart = decide(state, healthy=True, online=False, active=True, now=now)
        self.assertTrue(restart)
        self.assertEqual(state['reason'], 'account_reconnect_requested')
        for now in (5000, 5060, 5120, 30000):
            state, restart = decide(state, healthy=True, online=False, active=True, now=now)
            self.assertFalse(restart)
            self.assertEqual(state['reason'], 'login_required')

    def test_confirmed_online_resets_offline_attempt_but_unknown_does_not(self):
        previous = {'offlineRestartAttempted': True}
        unknown, _ = decide(previous, healthy=True, active=True, now=1000)
        self.assertTrue(unknown['offlineRestartAttempted'])
        online, restart = decide(previous, healthy=True, online=True, active=True, now=1000)
        self.assertFalse(online.get('offlineRestartAttempted', False))
        self.assertFalse(restart)

    def test_only_repeated_failed_probes_of_running_service_restart(self):
        state = {}
        for now in (1000, 1060):
            state, restart = decide(state, healthy=False, active=True, now=now)
            self.assertFalse(restart)
        state, restart = decide(state, healthy=False, active=True, now=1120)
        self.assertTrue(restart)
        self.assertEqual(state['restarts'], [1120])

    def test_recovery_resets_failures_and_manual_stop_is_preserved(self):
        state, restart = decide({'failures': 2}, healthy=True, active=True, now=1000)
        self.assertFalse(restart); self.assertEqual(state['failures'], 0)
        state, restart = decide({'failures': 5}, healthy=False, active=False, now=1000)
        self.assertFalse(restart)

    def test_cooldown_and_restart_budget_survive_process_restarts(self):
        state = {'failures': 8, 'restarts': [1000]}
        state, restart = decide(state, healthy=False, active=True, now=1200)
        self.assertFalse(restart)
        state, restart = decide({'failures': 8, 'restarts': [1000, 2000, 3000]}, healthy=False, active=True, now=5000)
        self.assertFalse(restart); self.assertEqual(state['reason'], 'restart_budget_exhausted')

    def test_expired_restart_window_does_not_disable_recovery_forever(self):
        state, restart = decide({'failures': 2, 'restarts': [1, 2, 3]}, healthy=False, active=True, now=30000)
        self.assertTrue(restart); self.assertEqual(state['restarts'], [30000])

if __name__ == '__main__': unittest.main()
