"""Minimal authenticated directory provisioner for QQ chat workspaces."""

from __future__ import annotations

import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


HOST = os.environ.get("BROKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("BROKER_PORT", "6191"))
ROOT = Path(os.environ.get("BROKER_ROOT", "/srv/qqcodex/chats")).resolve()
TOKEN_FILE = Path(os.environ["BROKER_TOKEN_FILE"])
WORKSPACE_RE = re.compile(r"^[a-f0-9]{64}$")


def load_token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


class Handler(BaseHTTPRequestHandler):
    server_version = "qq-workspace-broker/1"

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.client_address[0]} {fmt % args}", flush=True)

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self) -> bool:
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {load_token()}"
        return hmac.compare_digest(supplied, expected)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"ok": True})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        prefix = "/v1/workspaces/"
        if not self.path.startswith(prefix):
            self._json(404, {"error": "not found"})
            return
        if not self._authorized():
            self._json(403, {"error": "forbidden"})
            return
        workspace_id = self.path[len(prefix) :]
        if not WORKSPACE_RE.fullmatch(workspace_id):
            self._json(400, {"error": "invalid workspace id"})
            return
        target = (ROOT / workspace_id).resolve()
        if target.parent != ROOT:
            self._json(400, {"error": "invalid workspace path"})
            return
        target.mkdir(mode=0o700, parents=False, exist_ok=True)
        os.chmod(target, 0o700)
        self._json(200, {"ok": True, "path": str(target)})


if __name__ == "__main__":
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
