"""Build a minimal mihomo HTTP proxy config from explicitly selected nodes.

Input on stdin: {"nodes": [...], "token": "...", "port": 17891}.
Output on stdout: JSON (also valid YAML). Output contains credentials: write it
directly to a protected file; never to a log or terminal. Errors omit input data.

This builder does not resolve DNS. Deployment must independently verify that
node hostnames resolve to public addresses; syntax checks cannot stop rebinding.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sys
import uuid


ALLOWED_DOMAINS = (
    "chatgpt.com", "auth.openai.com", "api.openai.com", "ab.chatgpt.com",
)
OUTBOUND = "CODEX-OUT"
DOMAIN = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}\Z")
FINGERPRINTS = {"chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random", "randomized"}
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa", ".test", ".invalid", ".example")


def public_address(value, field="address"):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("invalid " + field)
    value = value.lower()
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not DOMAIN.fullmatch(value) or value.endswith(PRIVATE_SUFFIXES):
            raise ValueError("invalid " + field) from None
        # Special-use EC2 metadata hostname is not covered by .internal on all clouds.
        if value in {"metadata.google.internal", "instance-data.ec2.internal"}:
            raise ValueError("invalid " + field)
        return value
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ValueError("non-public " + field)
    return str(address)


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid " + field)
    return value


def safe_node(node, index):
    if not isinstance(node, dict) or node.get("type") != "vless" or node.get("network") != "ws":
        raise ValueError("only VLESS WebSocket nodes are supported")
    if not isinstance(node.get("uuid"), str):
        raise ValueError("invalid node UUID")
    try:
        identity = str(uuid.UUID(node["uuid"]))
    except (ValueError, AttributeError):
        raise ValueError("invalid node UUID") from None
    # Rebuild rather than merge: no caller rules, dialers, plugins, or file paths.
    result = {
        "name": f"node-{index}",
        "type": "vless",
        "server": public_address(node.get("server"), "node server"),
        "port": integer(node.get("port"), "node port", 1, 65535),
        "uuid": identity,
        "network": "ws",
        "tls": True,
        "skip-cert-verify": False,
        "udp": False,
    }
    if "servername" in node:
        result["servername"] = public_address(node["servername"], "TLS server name")
    if "client-fingerprint" in node:
        fingerprint = node["client-fingerprint"]
        if not isinstance(fingerprint, str) or fingerprint not in FINGERPRINTS:
            raise ValueError("unsupported client fingerprint")
        # Randomized uTLS profiles can advertise unsupported curves. Use native
        # TLS for those profiles; certificate validation remains mandatory.
        if fingerprint not in {'random', 'randomized'}:
            result["client-fingerprint"] = fingerprint
    if "alpn" in node:
        protocols = node["alpn"]
        if not isinstance(protocols, list) or not protocols or any(p not in ("http/1.1", "h2") for p in protocols):
            raise ValueError("unsupported ALPN")
        result["alpn"] = list(dict.fromkeys(protocols))
    websocket = node.get("ws-opts", {})
    if not isinstance(websocket, dict):
        raise ValueError("invalid WebSocket options")
    path = websocket.get("path", "/")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise ValueError("invalid WebSocket path")
    safe_ws = {"path": path}
    headers = websocket.get("headers", {})
    if not isinstance(headers, dict):
        raise ValueError("invalid WebSocket headers")
    host_headers = [value for key, value in headers.items() if isinstance(key, str) and key.lower() == "host"]
    if len(host_headers) > 1:
        raise ValueError("duplicate WebSocket Host")
    if host_headers:
        safe_ws["headers"] = {"Host": public_address(host_headers[0], "WebSocket Host")}
    if "max-early-data" in websocket:
        safe_ws["max-early-data"] = integer(websocket["max-early-data"], "early data limit", 0, 8192)
    if "early-data-header-name" in websocket:
        if websocket["early-data-header-name"] != "Sec-WebSocket-Protocol":
            raise ValueError("unsupported early data header")
        safe_ws["early-data-header-name"] = "Sec-WebSocket-Protocol"
    result["ws-opts"] = safe_ws
    return result


def build_config(nodes, token, port=17891):
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 16:
        raise ValueError("expected 1 to 16 selected nodes")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("invalid proxy token")
    port = integer(port, "listen port", 1024, 65535)
    selected = [safe_node(node, i + 1) for i, node in enumerate(nodes)]
    for node in selected:
        # This deployment intentionally has IPv6 disabled. Refuse an IPv6-only
        # literal instead of producing a valid-looking but unusable config.
        try:
            endpoint = ipaddress.ip_address(node['server'])
        except ValueError:
            continue
        if endpoint.version != 4:
            raise ValueError('this deployment requires an IPv4 node endpoint')
    return {
        "port": port,
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "authentication": ["codex:" + token],
        "skip-auth-prefixes": [],
        "mode": "rule",
        "log-level": "warning",
        "ipv6": False,
        "find-process-mode": "off",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "dns": {"enable": False},
        "tun": {"enable": False},
        "sniffer": {"enable": False},
        "proxies": selected,
        "proxy-groups": [{"name": OUTBOUND, "type": "select", "proxies": [node["name"] for node in selected]}],
        "rules": [f"AND,((DOMAIN,{domain}),(DST-PORT,443),(NETWORK,tcp)),{OUTBOUND}" for domain in ALLOWED_DOMAINS] + ["MATCH,REJECT"],
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def main():
    try:
        data = sys.stdin.buffer.read(262145)
        if len(data) > 262144:
            raise ValueError("input too large")
        request = json.loads(data, object_pairs_hook=unique_object)
        if not isinstance(request, dict) or set(request) - {"nodes", "token", "port"}:
            raise ValueError("invalid input options")
        config = build_config(request["nodes"], request["token"], request.get("port", 17891))
        encoded = json.dumps(config, ensure_ascii=True, indent=2)
    except (ValueError, KeyError, TypeError, UnicodeError):
        # Never include raw values, JSON decoder context, UUIDs, or node URLs.
        print("Invalid proxy input; configuration was not generated.", file=sys.stderr)
        return 2
    sys.stdout.write(encoded + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
