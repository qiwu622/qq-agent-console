from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "qq-pc-worker"


class DesktopBridgeDeploymentTests(unittest.TestCase):
    def test_ssh_reverse_forward_is_server_loopback_only(self):
        script = (DEPLOY / "qq-pc-tunnel-supervisor.sh").read_text(encoding="utf-8")
        self.assertIn("-R 127.0.0.1:36200:127.0.0.1:36200", script)
        self.assertNotIn("-R 0.0.0.0:36200", script)

    def test_worker_target_explicitly_starts_pc_admin(self):
        target = (DEPLOY / "qq-pc-worker.target").read_text(encoding="utf-8")
        self.assertIn("hapi-runner-pc-admin.service", target)
        self.assertIn("qq-pc-tunnel.service", target)

    def test_server_proxy_is_only_on_the_docker_bridge(self):
        socket = (DEPLOY / "qq-desktop-codex-proxy.socket").read_text(encoding="utf-8")
        service = (DEPLOY / "qq-desktop-codex-proxy.service").read_text(encoding="utf-8")
        self.assertIn("ListenStream=172.21.0.1:36201", socket)
        self.assertNotIn("ListenStream=0.0.0.0", socket)
        self.assertIn("127.0.0.1:36200", service)
        self.assertIn("NoNewPrivileges=true", service)

    def test_windows_tasks_run_hidden_as_limited_interactive_user(self):
        installer = (DEPLOY / "install-desktop-codex-autostart.ps1").read_text(encoding="utf-8")
        starter = (DEPLOY / "start-desktop-codex-bridge.ps1").read_text(encoding="utf-8")
        screenshot = (DEPLOY / "capture_screen.ps1").read_text(encoding="utf-8")
        self.assertIn("-LogonType Interactive", installer)
        self.assertIn("-RunLevel Limited", installer)
        self.assertIn("QQ_PYTHONW_EXE", installer)
        self.assertIn("-Execute $pythonw", installer)
        self.assertIn("encodedWslCommand", installer)
        self.assertIn("'D:\\Downloads\\qq-codex-bridge'", installer)
        self.assertIn("SetAccessRuleProtection($true, $false)", installer)
        self.assertIn("QQ Codex WSL Bootstrap", installer)
        self.assertIn("capture_screen.ps1", installer)
        self.assertIn("--exec /bin/sleep infinity", installer)
        self.assertNotIn("--exec /bin/true", installer)
        self.assertIn("pythonw", starter)
        self.assertNotIn("Write-Output", starter)
        self.assertIn("SetThreadDpiAwarenessContext([IntPtr](-4))", screenshot)
        for metric in (76, 77, 78, 79):
            self.assertIn(f"GetSystemMetrics({metric})", screenshot)
        self.assertIn("CopyFromScreen", screenshot)

    def test_mtu_service_remains_cap_net_admin_only_and_single_route(self):
        script = (DEPLOY / "qq-pc-route-mtu.sh").read_text(encoding="utf-8")
        unit = (DEPLOY / "qq-pc-route-mtu.service").read_text(encoding="utf-8")
        self.assertIn('target_cidr="8.162.24.147/32"', script)
        self.assertIn('required_mtu="1400"', script)
        self.assertIn('route replace "${target_cidr}"', script)
        self.assertNotIn("route replace default", script)
        self.assertIn("CapabilityBoundingSet=CAP_NET_ADMIN", unit)
        self.assertNotIn("CAP_SYS_ADMIN", unit)


if __name__ == "__main__":
    unittest.main()
