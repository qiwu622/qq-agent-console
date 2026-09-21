"""Run the real supervisor control flow with a live SSH and failing HAPI probe."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]/'deploy/qq-pc-worker/qq-pc-tunnel-supervisor.sh'


class TunnelHealthTests(unittest.TestCase):
    def simulate(self, source):
        loop = source[source.index('initial_route_signature='):]
        loop = loop.replace('/usr/bin/systemd-notify', 'notify')
        loop = loop.replace("/usr/bin/ss -H -ltn 'sport = :33007' | /usr/bin/grep -q .", 'true')
        harness = '''set -Eeuo pipefail
ticks=0
probes=0
start_ssh() { ssh_pid=$$; }
route_signature() { echo fixed-route; }
public_hub_healthy() { probes=$((probes+1)); return 1; }
notify() { :; }
cleanup() { echo TUNNEL_DESTROYED; exit 23; }
sleep() { ticks=$((ticks+1)); if ((ticks>=6)); then echo PRESERVED:$probes; exit 0; fi; }
'''+loop
        command = ['bash'] if shutil.which('bash') and not shutil.which('wsl') else ['wsl','-e','bash']
        result = subprocess.run(command,input=harness.encode(),capture_output=True,timeout=10)
        result.stdout, result.stderr = result.stdout.decode(errors='replace'), result.stderr.decode(errors='replace')
        return result

    def test_hapi_timeouts_cannot_destroy_a_live_desktop_tunnel(self):
        current = SOURCE.read_text(encoding='utf-8')
        # Replay the incident's single-health-failure -> break -> cleanup behaviour.
        old = re.sub(r'if ! public_hub_healthy; then.*?\n            fi',
                     'if ! public_hub_healthy; then\n                break\n            fi',current,flags=re.S)
        self.assertEqual(self.simulate(old).returncode,23)
        fixed = self.simulate(current)
        self.assertEqual(fixed.returncode,0,fixed.stdout+fixed.stderr)
        self.assertIn('PRESERVED:5',fixed.stdout)

if __name__=='__main__':unittest.main()
