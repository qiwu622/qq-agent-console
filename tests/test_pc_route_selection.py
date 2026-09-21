import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / "deploy/qq-pc-worker/qq-pc-select-route.py"
spec = importlib.util.spec_from_file_location("route_selector", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RouteTests(unittest.TestCase):
    def test_production_mirrored_network_prefers_physical_uplink(self):
        routes = [
            {"gateway": "198.18.0.2", "dev": "eth3", "metric": 1},
            {"gateway": "10.96.215.74", "dev": "eth0", "metric": 50},
        ]
        self.assertEqual(module.select_route(routes), "via 10.96.215.74 dev eth0")

    def test_gateway_change_is_not_hardcoded(self):
        self.assertEqual(module.select_route([{"gateway": "192.168.1.1", "dev": "eth1"}]),
                         "via 192.168.1.1 dev eth1")

    def test_proxy_only_network_fails_without_selecting_tunnel(self):
        with self.assertRaises(ValueError):
            module.select_route([{"gateway": "198.18.0.2", "dev": "eth3"}])

    def test_vpn_default_with_private_gateway_is_excluded(self):
        with self.assertRaises(ValueError):
            module.select_route([{"gateway": "10.0.0.1", "dev": "tun0"}])


if __name__ == "__main__":
    unittest.main()
