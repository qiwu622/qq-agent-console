#!/usr/bin/env python3
"""Choose a physical default route, excluding proxy/VPN tunnel defaults."""
import ipaddress
import json
import re
import sys


def select_route(routes):
    candidates = []
    for route in routes:
        device = str(route.get("dev", ""))
        gateway = route.get("gateway", "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", device) or re.match(r"(?i)(tun|tap|wg|meta|clash|mihomo)", device):
            continue
        try:
            address = ipaddress.IPv4Address(gateway)
        except ipaddress.AddressValueError:
            continue
        if address in ipaddress.IPv4Network("198.18.0.0/15"):
            continue
        candidates.append(route)
    if not candidates:
        raise ValueError("No physical IPv4 default route is available")
    route = min(candidates, key=lambda r: int(r.get("metric", 0)))
    return f"via {ipaddress.IPv4Address(route['gateway'])} dev {route['dev']}"


if __name__ == "__main__":
    try:
        print(select_route(json.load(sys.stdin)))
    except (ValueError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
