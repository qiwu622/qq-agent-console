import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "build_config.py"
spec = importlib.util.spec_from_file_location("build_codex_proxy_config", SOURCE)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
TEST_TOKEN = "unit_test_placeholder_not_a_real_secret_123456"


def node():
    return {
        "name": "must-not-survive",
        "type": "vless", "network": "ws", "server": "edge.provider.com", "port": 443,
        "uuid": "11111111-2222-4333-8444-555555555555", "tls": False, "skip-cert-verify": True,
        "servername": "edge.provider.com", "client-fingerprint": "chrome",
        "ws-opts": {"path": "/socket?ed=2560", "headers": {"Host": "edge.provider.com"}},
    }


class BuildConfigTests(unittest.TestCase):
    def test_randomized_fingerprint_uses_native_verified_tls(self):
        for fingerprint in ('random', 'randomized'):
            selected = node()
            selected['client-fingerprint'] = fingerprint
            output = self.config([selected])['proxies'][0]
            self.assertNotIn('client-fingerprint', output)
            self.assertIs(output['tls'], True)
            self.assertIs(output['skip-cert-verify'], False)

    def test_ipv6_only_endpoint_rejected_when_ipv6_disabled(self):
        selected = node()
        selected['server'] = '2606:4700:4700::1111'
        with self.assertRaises(ValueError):
            self.config([selected])

    def config(self, selected=None, **kwargs):
        return builder.build_config([node()] if selected is None else selected, TEST_TOKEN, **kwargs)

    def test_authenticated_loopback_http_only(self):
        config = self.config()
        self.assertEqual(config["port"], 17891)
        self.assertEqual(config["bind-address"], "127.0.0.1")
        self.assertIs(config["allow-lan"], False)
        self.assertEqual(config["authentication"], ["codex:" + TEST_TOKEN])
        self.assertEqual(config["skip-auth-prefixes"], [])
        for option in ("mixed-port", "socks-port", "redir-port", "tproxy-port", "external-controller", "external-controller-unix", "external-ui", "listeners", "proxy-providers"):
            self.assertNotIn(option, config)
        for option in ("dns", "tun", "sniffer"):
            self.assertEqual(config[option], {"enable": False})

    def test_tls_and_certificate_checks_forced(self):
        output = self.config()["proxies"][0]
        self.assertIs(output["tls"], True)
        self.assertIs(output["skip-cert-verify"], False)
        self.assertIs(output["udp"], False)
        self.assertEqual(output["name"], "node-1")
        self.assertEqual(output["ws-opts"]["path"], "/socket?ed=2560")

    def test_exact_domain_port_protocol_rules_no_direct_fallback(self):
        config = self.config()
        self.assertEqual(config["mode"], "rule")
        self.assertEqual(config["rules"][-1], "MATCH,REJECT")
        self.assertEqual(config["rules"][:-1], [
            f"AND,((DOMAIN,{domain}),(DST-PORT,443),(NETWORK,tcp)),CODEX-OUT"
            for domain in ("chatgpt.com", "auth.openai.com", "api.openai.com", "ab.chatgpt.com")
        ])
        self.assertNotIn("DIRECT", json.dumps(config))
        self.assertNotIn("DOMAIN-SUFFIX", json.dumps(config))

    def test_unknown_node_and_nested_fields_never_imported(self):
        selected = node()
        selected.update({"dialer-proxy": "DIRECT", "plugin": "shell", "plugin-opts": {"command": "untrusted"}, "hosts": {"chatgpt.com": "127.0.0.1"}, "reality-opts": {"public-key": "not-allowed"}})
        selected["ws-opts"].update({"v2ray-http-upgrade": True, "arbitrary": "not-allowed"})
        selected["ws-opts"]["headers"].update({"Authorization": "not-allowed", "Cookie": "not-allowed"})
        output = self.config([selected])["proxies"][0]
        for field in ("dialer-proxy", "plugin", "plugin-opts", "hosts", "reality-opts"):
            self.assertNotIn(field, output)
        self.assertEqual(output["ws-opts"], {"path": "/socket?ed=2560", "headers": {"Host": "edge.provider.com"}})
        self.assertNotIn("not-allowed", json.dumps(output))

    def test_private_special_and_malformed_endpoints_rejected(self):
        addresses = ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "localhost", "host.localhost", "host.local", "host.internal", "router.lan", "metadata.google.internal", "https://edge.provider.com", "edge.provider.com:443", "user@edge.provider.com", "edge.provider.com\n", "2130706433", "127.1", "0x7f000001")
        for address in addresses:
            with self.subTest(address=address):
                selected = node()
                selected["server"] = address
                with self.assertRaises(ValueError):
                    self.config([selected])

    def test_private_sni_and_host_rejected(self):
        for field in ("servername", "host"):
            selected = node()
            if field == "servername":
                selected[field] = "localhost"
            else:
                selected["ws-opts"]["headers"]["Host"] = "127.0.0.1"
            with self.assertRaises(ValueError):
                self.config([selected])

    def test_public_ip_accepted(self):
        for address in ("1.1.1.1", "8.8.8.8"):
            selected = node()
            selected["server"] = address
            self.assertEqual(self.config([selected])["proxies"][0]["server"], address)

    def test_fixed_select_has_no_fallback_health_network(self):
        config = self.config([node(), node()])
        self.assertEqual(config["proxy-groups"], [{"name": "CODEX-OUT", "type": "select", "proxies": ["node-1", "node-2"]}])
        self.assertNotIn("url", config["proxy-groups"][0])
        self.assertIs(config["profile"]["store-selected"], False)

    def test_invalid_token_port_protocol_and_uuid(self):
        for token in ("short", "x" * 31, "x" * 257, "x" * 32 + ":", "x" * 32 + "\n", None):
            with self.assertRaises(ValueError):
                builder.build_config([node()], token)
        for port in (True, 0, 80, 65536, "17891"):
            with self.assertRaises(ValueError):
                self.config(port=port)
        for field, value in (("type", "trojan"), ("network", "tcp"), ("uuid", "bad"), ("port", True), ("port", 0)):
            selected = node()
            selected[field] = value
            with self.assertRaises(ValueError):
                self.config([selected])

    def test_options_and_header_injection_rejected(self):
        for options in ({"path": "wss://elsewhere.com/"}, {"path": "/\r\nHost: localhost"}, {"headers": {"Host": "edge.provider.com", "host": "elsewhere.com"}}, {"max-early-data": -1}, {"early-data-header-name": "Authorization"}):
            selected = node()
            selected["ws-opts"] = options
            with self.assertRaises(ValueError):
                self.config([selected])

    def test_input_not_mutated_and_no_nodes_rejected(self):
        selected = node()
        original = copy.deepcopy(selected)
        self.config([selected])
        self.assertEqual(selected, original)
        for nodes in ([], None, {}, [node()] * 17):
            with self.assertRaises(ValueError):
                builder.build_config(nodes, TEST_TOKEN)

    def test_cli_real_process_outputs_parseable_config_without_diagnostics(self):
        run = subprocess.run([sys.executable, str(SOURCE)], input=json.dumps({"nodes": [node()], "token": TEST_TOKEN}), text=True, capture_output=True)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stderr, "")
        self.assertEqual(json.loads(run.stdout), self.config())

    def test_cli_errors_never_echo_secrets_or_partial_config(self):
        invalid = [json.dumps({"nodes": [node()], "token": TEST_TOKEN, "controller": "unsafe"}), '{"token":"' + TEST_TOKEN + '",broken', json.dumps({"nodes": [node()], "token": "bad-secret-never-echo"}), '{"nodes":[],"nodes":[],"token":"' + TEST_TOKEN + '"}']
        for data in invalid:
            with self.subTest(kind=len(data)):
                run = subprocess.run([sys.executable, str(SOURCE)], input=data, text=True, capture_output=True)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, "")
                self.assertEqual(run.stderr.strip(), "Invalid proxy input; configuration was not generated.")
                self.assertNotIn(TEST_TOKEN, run.stderr)
                self.assertNotIn("11111111", run.stderr)


if __name__ == "__main__":
    unittest.main()
