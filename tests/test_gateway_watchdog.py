import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra.qq_gateway_watchdog import decide


class WatchdogTests(unittest.TestCase):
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
