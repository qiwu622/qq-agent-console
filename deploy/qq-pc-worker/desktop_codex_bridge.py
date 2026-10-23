"""Loopback-only bridge for controlling the signed-in Windows Codex desktop app.

The bridge exposes a small authenticated action API. The desktop app's own tools
transport supplies live state and messages; a CLI app-server supplies the durable
index and manages bridge-created turns. Screenshots use physical screen pixels.
"""

from __future__ import annotations

import base64
import ctypes
import hmac
import json
import locale
import os
import queue
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 36200
MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 120_000
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
ALLOWED_MODELS = {"gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"}
ALLOWED_EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
DEFAULT_MODEL = "gpt-5.6-sol"
DEFAULT_EFFORT = "max"
PROJECT_MARKERS = {
    ".git",
    "AGENTS.md",
    "Cargo.toml",
    "go.mod",
    "package.json",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
    "settings.gradle",
    "settings.gradle.kts",
}
TEXT_METADATA_SUFFIXES = {
    ".json",
    ".md",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}
SKIP_DIRECTORY_NAMES = {
    "$recycle.bin",
    ".cache",
    ".gradle",
    ".idea",
    ".next",
    ".pnpm-store",
    ".venv",
    "appdata",
    "application data",
    "dist",
    "library",
    "node_modules",
    "program files",
    "program files (x86)",
    "programdata",
    "recovery",
    "system volume information",
    "windows",
}
SECRET_RE = re.compile(
    r"(?i)(authorization|bearer|token|secret|password|passwd|api[_-]?key)"
    r"(\s*[:=]?\s*)([^\s,;]+)"
)
LOCAL_ENV_KEYS = {
    "QQ_DESKTOP_BRIDGE_TOKEN",
    "QQ_DESKTOP_BRIDGE_PORT",
    "QQ_DESKTOP_SEARCH_ROOTS",
    "QQ_CODEX_EXE",
    "QQ_PYTHONW_EXE",
}
APPROVAL_METHODS = {
    "item/commandExecution/requestApproval": "command",
    "item/fileChange/requestApproval": "file_change",
    "permissions/requestApproval": "permissions",
}
APPROVAL_DECISIONS = {"accept", "acceptForSession", "decline", "cancel"}
ACTIVE_TURN_STATUSES = {"active", "inprogress", "pending", "running", "waiting"}
TERMINAL_TURN_STATUSES = {"cancelled", "completed", "failed", "interrupted"}
MAX_STATUS_TEXT_CHARS = 12_000


class BridgeError(RuntimeError):
    """Safe operational error returned to the authenticated administrator."""


class CodexProtocolError(BridgeError):
    """A valid app-server response that rejected one protocol operation."""


MAX_NATIVE_FRAME_BYTES = 8 * 1024 * 1024
# Recent desktop releases give app tools their own prefix. Legacy releases used
# browser-use for both services; log discovery still requires the app-tools event.
APP_TOOLS_PIPE_RE = re.compile(r"\\\\\.\\pipe\\codex-(?:app-tools|browser-use)-[0-9a-f-]{36}")


def desktop_pipe_candidates() -> list[str]:
    """Discover the app-tools pipe, never a browser automation pipe with a similar name."""
    values = []
    inherited = os.environ.get("CODEX_APP_TOOLS_PIPE_PATH", "")
    if APP_TOOLS_PIPE_RE.fullmatch(inherited):
        values.append(inherited)
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    log_roots = [local_data / "Codex" / "Logs"]
    # The Store app sees a virtualized LocalAppData. An ordinary scheduled task
    # must also look at the package's physical logs instead of stale public logs.
    log_roots.extend((local_data / "Packages").glob("OpenAI.Codex_*/LocalCache/Local/Codex/Logs"))
    # Each desktop process records its app-tools pipe at startup in its t0 log.
    try:
        logs = sorted((path for root in log_roots for path in root.glob("*/*/*/codex-desktop-*-t0-*.log")),
                      key=lambda path: path.stat().st_mtime, reverse=True)[:8]
        for path in logs:
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream.read(256 * 1024).splitlines():
                    if "dynamic_app_tools_listening" not in line:
                        continue
                    match = APP_TOOLS_PIPE_RE.search(line)
                    if match and match.group() not in values:
                        values.append(match.group())
    except OSError:
        pass
    return values


def native_pipe_request(pipe_paths: list[str], request: dict) -> dict:
    """One framed request in a disposable subprocess; the parent bounds all pipe I/O."""
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_NATIVE_FRAME_BYTES:
        raise BridgeError("Codex desktop request is too large")
    pipe = None
    connection_errors = set()
    for path in pipe_paths:
        if not APP_TOOLS_PIPE_RE.fullmatch(path):
            continue
        try:
            pipe = open(path, "r+b", buffering=0)
            break
        except OSError as exc:
            connection_errors.add(str(getattr(exc, "winerror", None) or exc.errno))
            continue
    if pipe is None:
        raise BridgeError("Codex desktop pipe is unavailable (OS errors: " + ",".join(sorted(connection_errors)) + ")")
    with pipe:
        frame = memoryview(struct.pack("<I", len(payload)) + payload)
        while frame:
            written = pipe.write(frame)
            if not written:
                raise BridgeError("Codex desktop pipe closed while writing")
            frame = frame[written:]

        def read_exact(size: int) -> bytes:
            chunks = bytearray()
            while len(chunks) < size:
                chunk = pipe.read(size - len(chunks))
                if not chunk:
                    raise BridgeError("Codex desktop pipe closed while reading")
                chunks.extend(chunk)
            return bytes(chunks)

        size = struct.unpack("<I", read_exact(4))[0]
        if size > MAX_NATIVE_FRAME_BYTES:
            raise BridgeError("Codex desktop response is too large")
        response = json.loads(read_exact(size))
        if not isinstance(response, dict) or response.get("id") != request.get("id"):
            raise BridgeError("Codex desktop returned an invalid response")
        return response


class CodexDesktopClient:
    """Use the installed app's own tools transport to see desktop-owned active turns.

    Wire format follows the bundled codex-app-tools/server.mjs NativePipeClient.
    A second CLI app-server cannot report or steer turns owned by the desktop app.
    """

    def call_tool(self, name: str, arguments: dict, thread_id: str) -> dict:
        if name not in {"list_threads", "read_thread", "send_message_to_thread"}:
            raise BridgeError("unsupported native desktop tool")
        paths = desktop_pipe_candidates()
        if not paths:
            raise BridgeError("Codex desktop app is not connected")
        call_id = "qq-bridge-" + uuid.uuid4().hex
        request = {
            "jsonrpc": "2.0", "id": call_id, "method": "tools/call",
            "params": {
                "namespace": "codex_app", "tool": name, "arguments": arguments,
                "callerSource": "codex", "hostId": "local",
                "threadId": validate_uuid(thread_id), "turnId": call_id, "callId": call_id,
            },
        }
        helper_exe = Path(sys.executable)
        # pythonw intentionally has no sys.stdin/stdout even with redirected OS
        # handles. Use python.exe with CREATE_NO_WINDOW for the framed helper.
        if helper_exe.name.casefold() == "pythonw.exe":
            helper_exe = helper_exe.with_name("python.exe")
        try:
            completed = subprocess.run(
                [str(helper_exe), str(Path(__file__).resolve()), "--desktop-native-request"],
                input=json.dumps({"paths": paths, "request": request}).encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # A send may already have reached the app. Never replay it on another connection.
            detail = "; delivery is uncertain, do not automatically resend" if name == "send_message_to_thread" else ""
            raise BridgeError("Codex desktop request timed out" + detail) from exc
        if completed.returncode:
            raise BridgeError(sanitise_error(decode_process_text(completed.stderr)))
        try:
            response = json.loads(completed.stdout)
            if response.get("error"):
                raise BridgeError(sanitise_error(response["error"].get("message")))
            result = response.get("result") or {}
            texts = [item["text"] for item in result.get("contentItems", []) if item.get("type") == "inputText"]
            if result.get("success") is not True:
                raise BridgeError(sanitise_error(" ".join(texts) or "Codex desktop tool failed"))
            for value in texts:
                try:
                    data = json.loads(value)
                except (TypeError, ValueError):
                    continue
                if isinstance(data, dict):
                    return data
            # Some mutation tools return plain acknowledgements.
            if name == "send_message_to_thread" and texts:
                return {"acknowledged": True, "message": " ".join(texts)[:1000]}
        except (TypeError, ValueError, AttributeError) as exc:
            raise BridgeError("Codex desktop returned an invalid tool response") from exc
        raise BridgeError("Codex desktop returned no structured result")


def load_local_environment(path: Path | None = None) -> None:
    env_path = path or Path(__file__).with_name("bridge.env")
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        key, separator, content = value.partition("=")
        if not separator or key not in LOCAL_ENV_KEYS:
            raise BridgeError("desktop bridge environment file contains an unsupported key")
        if key not in os.environ:
            os.environ[key] = content


def sanitise_error(value: object, limit: int = 700) -> str:
    text = str(value or "unknown error").replace("\x00", "")
    text = SECRET_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}[hidden]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] or "unknown error"


def normalise_turn_status(value: object) -> str:
    return re.sub(r"[^a-z]", "", str(value or "").casefold())


def turn_is_active(value: object) -> bool:
    return normalise_turn_status(value) in ACTIVE_TURN_STATUSES


def select_agent_text(turn: object, *, commentary: bool = False) -> str:
    if not isinstance(turn, dict):
        return ""
    items = turn.get("items")
    if not isinstance(items, list):
        return ""
    candidates = [
        item for item in items
        if isinstance(item, dict)
        and item.get("type") == "agentMessage"
        and isinstance(item.get("text"), str)
        and item.get("text")
    ]
    if commentary:
        selected = next(
            (item for item in reversed(candidates) if item.get("phase") == "commentary"),
            None,
        )
    else:
        selected = next(
            (item for item in reversed(candidates) if item.get("phase") == "final_answer"),
            None,
        ) or next(
            (item for item in reversed(candidates) if item.get("phase") != "commentary"),
            None,
        )
    return str((selected or {}).get("text") or "")[:MAX_STATUS_TEXT_CHARS]


def safe_turn(turn: object) -> dict:
    if not isinstance(turn, dict):
        return {}
    error = turn.get("error")
    retryable = network_failure(turn.get('status'), error)
    if isinstance(error, dict):
        error = error.get("message") or error.get("additionalDetails") or error.get("code")
    return {
        "id": str(turn.get("id") or "")[:80],
        "status": str(turn.get("status") or "")[:40],
        "startedAt": turn.get("startedAt"),
        "completedAt": turn.get("completedAt"),
        "durationMs": turn.get("durationMs"),
        "item_count": len(turn.get("items") or []) if isinstance(turn.get("items"), list) else 0,
        "error": sanitise_error(error) if error else "",
        "network_retryable": retryable,
    }


def network_failure(status, error):
    """Only explicit failed network turns can be continued automatically."""
    if normalise_turn_status(status) != 'failed' or not error:
        return False
    code = error.get('codexErrorInfo') if isinstance(error, dict) else None
    http = None
    if isinstance(code, dict) and len(code) == 1:
        code, detail = next(iter(code.items()))
        http = detail.get('httpStatusCode') if isinstance(detail, dict) else None
    key = re.sub(r'[^a-z]', '', str(code or '').casefold())
    if key in ('responsestreamconnectionfailed', 'responsestreamdisconnected', 'httpconnectionfailed'):
        return http is None or type(http) is int and http >= 500
    if key:
        return False
    text = str((error.get('message') or '') if isinstance(error, dict) else error).lower()
    return any(phrase in text for phrase in (
        'stream disconnected before completion', 'connection reset by peer',
        'error sending request for url', 'tcp connect error', 'dns error', 'tls handshake',
    )) and not any(phrase in text for phrase in ('unauthorized', 'usage limit', 'rate limit', '401', '403', '429'))


def normalise_search(value: object) -> str:
    return re.sub(r"[\s\\/：:，,。.!！?？_\-]+", "", str(value or "")).casefold()


def validate_uuid(value: object) -> str:
    try:
        return str(uuid.UUID(str(value or "")))
    except (ValueError, AttributeError) as exc:
        raise BridgeError("thread_id must be a UUID") from exc


def validate_model_effort(model: object = None, effort: object = None) -> tuple[str | None, str | None]:
    model_value = str(model or "").strip() or DEFAULT_MODEL
    effort_value = str(effort or "").strip().lower() or DEFAULT_EFFORT
    if model_value is not None and model_value not in ALLOWED_MODELS:
        raise BridgeError("unsupported Codex model")
    if effort_value is not None and effort_value not in ALLOWED_EFFORTS:
        raise BridgeError("unsupported reasoning effort")
    if model_value == "gpt-5.6-luna" and effort_value == "ultra":
        raise BridgeError("gpt-5.6-luna does not support ultra")
    return model_value, effort_value


def validate_windows_directory(value: object) -> str:
    raw = str(value or "").strip().strip('"')
    if not re.fullmatch(r"[A-Za-z]:\\(?:[^\x00\r\n]*)", raw):
        raise BridgeError("project_path must be an absolute Windows drive path")
    path = Path(raw)
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise BridgeError("project directory does not exist") from exc
    if not resolved.is_dir():
        raise BridgeError("project_path is not a directory")
    return str(resolved)


def locate_codex_exe() -> str:
    configured = os.environ.get("QQ_CODEX_EXE", "").strip().strip('"')
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    candidates.extend(
        sorted(
            (local_app_data / "OpenAI" / "Codex" / "bin").glob("*/codex.exe"),
            key=lambda item: item.stat().st_mtime if item.exists() else 0,
            reverse=True,
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    raise BridgeError("Codex desktop CLI was not found")


def decode_process_text(value: bytes) -> str:
    for encoding in ("utf-8", locale.getpreferredencoding(False), "gb18030"):
        try:
            return value.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return value.decode("utf-8", errors="replace")


class CodexAppServer:
    def __init__(self, codex_exe: str):
        self.codex_exe = codex_exe
        self._process: subprocess.Popen[bytes] | None = None
        self._pending: dict[int, queue.Queue[dict]] = {}
        self._next_id = 1
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._approval_lock = threading.Lock()
        self._approvals: dict[str, dict] = {}
        self._turn_state_lock = threading.Lock()
        self._turn_states: dict[str, dict] = {}
        self._turn_revision = 0

    def _spawn(self) -> None:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for attempt in range(2):
            try:
                self._process = subprocess.Popen(
                    [self.codex_exe, "app-server"],
                    cwd=os.environ.get("TEMP") or str(Path.home()),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=creation_flags,
                )
                break
            except FileNotFoundError as exc:
                if attempt:
                    raise BridgeError('Codex executable disappeared during update; retry after the update completes') from exc
                # App updates replace the hash-named bin directory while this
                # long-lived bridge retains the old path. No process started,
                # so resolving and retrying this spawn cannot replay an action.
                self.codex_exe = locate_codex_exe()
        threading.Thread(target=self._read_loop, daemon=True, name="codex-app-server-reader").start()
        self._rpc(
            "initialize",
            {
                "clientInfo": {"name": "qq-desktop-codex-bridge", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
            timeout=20,
        )
        self._notify("initialized", {})

    def ensure_started(self) -> None:
        with self._lifecycle_lock:
            if self._process is not None and self._process.poll() is None:
                return
            self._spawn()

    def restart(self) -> None:
        with self._lifecycle_lock:
            process = self._process
            self._process = None
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            with self._approval_lock:
                self._approvals.clear()
            with self._turn_state_lock:
                for state in self._turn_states.values():
                    if state.get("active"):
                        self._turn_revision += 1
                        state.update(
                            {
                                "active": False,
                                "status": "failed",
                                "error": "Codex app-server restarted before the turn completed",
                                "updated_at": time.time(),
                                "revision": self._turn_revision,
                            }
                        )

    def close(self) -> None:
        self.restart()

    def request(self, method: str, params: dict, timeout: int = 25) -> dict:
        self.ensure_started()
        try:
            return self._rpc(method, params, timeout=timeout)
        except CodexProtocolError:
            raise
        except Exception:
            self.restart()
            raise

    def _rpc(self, method: str, params: dict, timeout: int) -> dict:
        with self._pending_lock:
            request_id = self._next_id
            self._next_id += 1
            response_queue: queue.Queue[dict] = queue.Queue(maxsize=1)
            self._pending[request_id] = response_queue
        try:
            self._write({"id": request_id, "method": method, "params": params})
            try:
                response = response_queue.get(timeout=timeout)
            except queue.Empty as exc:
                raise BridgeError(f"Codex app-server timed out during {method}") from exc
            error = response.get("error")
            if isinstance(error, dict):
                raise CodexProtocolError(
                    sanitise_error(error.get("message") or "Codex app-server error")
                )
            result = response.get("result")
            return result if isinstance(result, dict) else {}
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def _notify(self, method: str, params: dict) -> None:
        self._write({"method": method, "params": params})

    def _write(self, payload: dict) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            process = self._process
            if process is None or process.poll() is not None or process.stdin is None:
                raise BridgeError("Codex app-server is offline")
            process.stdin.write(data)
            process.stdin.flush()

    def _touch_turn_state(self, state: dict) -> None:
        self._turn_revision += 1
        state["revision"] = self._turn_revision
        state["updated_at"] = time.time()

    def record_started_turn(self, thread_id: object, turn: object) -> None:
        thread_value = str(thread_id or "")[:80]
        if not thread_value or not isinstance(turn, dict):
            return
        turn_id = str(turn.get("id") or "")[:80]
        if not turn_id:
            return
        with self._turn_state_lock:
            previous = self._turn_states.get(thread_value)
            state = previous if previous and previous.get("turn_id") == turn_id else {}
            state["thread_id"] = thread_value
            state["turn_id"] = turn_id
            if normalise_turn_status(state.get("status")) not in TERMINAL_TURN_STATUSES:
                state["status"] = str(turn.get("status") or "inProgress")[:40]
                state["active"] = True
                state["error"] = ""
            self._touch_turn_state(state)
            self._turn_states[thread_value] = state

    def _record_turn_notification(self, message: dict) -> None:
        method = str(message.get("method") or "")
        if method not in {"turn/started", "turn/completed", "item/completed"}:
            return
        params = message.get("params")
        if not isinstance(params, dict):
            return
        thread_id = str(params.get("threadId") or "")[:80]
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = str((turn or {}).get("id") or params.get("turnId") or "")[:80]
        if not thread_id:
            return
        with self._turn_state_lock:
            previous = self._turn_states.get(thread_id)
            if previous and turn_id and previous.get("turn_id") not in (None, "", turn_id):
                state: dict = {}
            else:
                state = previous or {}
            state["thread_id"] = thread_id
            if turn_id:
                state["turn_id"] = turn_id

            if method == "turn/started":
                state["status"] = str((turn or {}).get("status") or "inProgress")[:40]
                state["active"] = True
                state["error"] = ""
            elif method == "item/completed":
                item = params.get("item")
                if isinstance(item, dict) and item.get("type") == "agentMessage":
                    text = str(item.get("text") or "")[:MAX_STATUS_TEXT_CHARS]
                    phase = str(item.get("phase") or "")
                    if text and phase == "commentary":
                        state["latest_commentary"] = text
                    elif text:
                        state["final_response"] = text
                state.setdefault("status", "inProgress")
                state.setdefault("active", True)
            else:
                status = str((turn or {}).get("status") or "completed")[:40]
                state["status"] = status
                state["active"] = turn_is_active(status)
                error = (turn or {}).get("error")
                state['network_retryable'] = network_failure(status, error)
                if isinstance(error, dict):
                    error = error.get("message") or error.get("additionalDetails") or error.get("code")
                state["error"] = sanitise_error(error) if error else ""
                final_response = select_agent_text(turn)
                commentary = select_agent_text(turn, commentary=True)
                if final_response:
                    state["final_response"] = final_response
                if commentary:
                    state["latest_commentary"] = commentary
            self._touch_turn_state(state)
            self._turn_states[thread_id] = state

    def turn_state(self, thread_id: object) -> dict:
        with self._turn_state_lock:
            state = self._turn_states.get(str(thread_id or ""))
            return dict(state) if state else {}

    def _record_approval(self, message: dict) -> None:
        method = str(message.get("method") or "")
        kind = APPROVAL_METHODS.get(method)
        params = message.get("params")
        if not kind or "id" not in message or not isinstance(params, dict):
            return
        public_id = uuid.uuid4().hex
        command = params.get("command")
        if command in (None, ""):
            command = params.get("commandActions")
        approval = {
            "_rpc_id": message.get("id"),
            "approval_id": public_id,
            "kind": kind,
            "thread_id": str(params.get("threadId") or "")[:80],
            "turn_id": str(params.get("turnId") or "")[:80],
            "item_id": str(params.get("itemId") or "")[:80],
            "reason": sanitise_error(params.get("reason") or "Codex requires approval", 700),
            "command": sanitise_error(
                json.dumps(command, ensure_ascii=False) if isinstance(command, (dict, list)) else command,
                1200,
            ) if command not in (None, "") else "",
            "cwd": sanitise_error(params.get("cwd") or "", 600),
            "network": sanitise_error(
                json.dumps(params.get("networkApprovalContext"), ensure_ascii=False), 700
            ) if params.get("networkApprovalContext") else "",
            "permissions": sanitise_error(
                json.dumps(
                    params.get("additionalPermissions") or params.get("permissions"),
                    ensure_ascii=False,
                ),
                900,
            ) if (params.get("additionalPermissions") or params.get("permissions")) else "",
            "available_decisions": [
                value for value in (params.get("availableDecisions") or [])
                if isinstance(value, str) and value in APPROVAL_DECISIONS
            ],
        }
        with self._approval_lock:
            self._approvals[public_id] = approval

    def pending_approvals(self, thread_id: str | None = None) -> list[dict]:
        with self._approval_lock:
            values = list(self._approvals.values())
        result = []
        for item in values:
            if thread_id and item.get("thread_id") != thread_id:
                continue
            result.append({key: value for key, value in item.items() if not key.startswith("_")})
        return result

    def resolve_approval(self, approval_id: object, decision: object) -> dict:
        public_id = str(approval_id or "").strip().lower()
        selected = str(decision or "").strip()
        if not re.fullmatch(r"[0-9a-f]{32}", public_id):
            raise BridgeError("desktop approval was not found")
        if selected not in APPROVAL_DECISIONS:
            raise BridgeError("desktop approval decision is invalid")
        with self._approval_lock:
            approval = self._approvals.get(public_id)
        if approval is None:
            raise BridgeError("desktop approval was not found")
        available = approval.get("available_decisions") or []
        if available and selected not in available:
            raise BridgeError("desktop approval decision is unavailable")
        self._write({"id": approval["_rpc_id"], "result": {"decision": selected}})
        with self._approval_lock:
            if self._approvals.get(public_id) is approval:
                self._approvals.pop(public_id, None)
        return {"resolved": True, "approval_id": public_id, "decision": selected}

    def _clear_resolved_approval(self, request_id: object) -> None:
        with self._approval_lock:
            stale = [key for key, value in self._approvals.items() if value.get("_rpc_id") == request_id]
            for key in stale:
                self._approvals.pop(key, None)

    def _read_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        while True:
            line = process.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(decode_process_text(line))
            except (json.JSONDecodeError, UnicodeError):
                continue
            method = message.get("method")
            if isinstance(method, str):
                self._record_turn_notification(message)
                if method in APPROVAL_METHODS:
                    self._record_approval(message)
                elif method == "serverRequest/resolved":
                    params = message.get("params") or {}
                    self._clear_resolved_approval(params.get("requestId"))
                continue
            request_id = message.get("id")
            if not isinstance(request_id, int):
                continue
            with self._pending_lock:
                target = self._pending.get(request_id)
            if target is not None:
                try:
                    target.put_nowait(message)
                except queue.Full:
                    pass


class DisplayAwakeLeases:
    """Hold Windows idle display/system requests on ONE dedicated thread.

    Each monitor has its own expiring lease. Neither persistent power settings
    nor the user's explicit sleep/lock actions are changed.
    """
    def __init__(self, set_state=None, clock=time.monotonic):
        self._set_state = set_state or self._windows_state
        self._clock = clock
        self._condition = threading.Condition()
        self._leases = {}
        self._released = {}
        self._revision = self._applied = 0
        self._awake = False
        self._error = ''
        self._stopping = False
        self._worker = threading.Thread(target=self._run, daemon=True, name='qq-monitor-display-awake')
        self._worker.start()

    @staticmethod
    def _windows_state(awake):
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        call = kernel.SetThreadExecutionState
        call.argtypes = [ctypes.c_uint]
        call.restype = ctypes.c_uint
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        if not call(0x80000003 if awake else 0x80000000):
            raise ctypes.WinError(ctypes.get_last_error())

    def update(self, lease_id, active, ttl_seconds=180):
        lease_id = validate_uuid(lease_id)
        if type(active) is not bool:
            raise BridgeError('active must be a boolean')
        if type(ttl_seconds) is not int or not 30 <= ttl_seconds <= 300:
            raise BridgeError('awake lease TTL must be between 30 and 300 seconds')
        with self._condition:
            if self._stopping:
                raise BridgeError('display keep-awake service is stopping')
            now = self._clock()
            if active:
                # A delayed renewal must not resurrect a monitor already closed.
                if self._released.get(lease_id, 0) > now:
                    raise BridgeError('display keep-awake lease was already released')
                if lease_id not in self._leases and len(self._leases) >= 64:
                    raise BridgeError('too many display keep-awake leases')
                self._leases[lease_id] = now + ttl_seconds
            else:
                self._leases.pop(lease_id, None)
                self._released[lease_id] = now + 600
                while len(self._released) > 4096:
                    self._released.pop(next(iter(self._released)))
            self._revision += 1
            revision = self._revision
            self._condition.notify_all()
            if not self._condition.wait_for(lambda: self._applied >= revision, timeout=3):
                raise BridgeError('display keep-awake update timed out')
            if self._error:
                raise BridgeError('Windows display keep-awake failed: ' + self._error)
            return {'lease_id':lease_id, 'active':lease_id in self._leases,
                    'display_required':self._awake, 'system_required':self._awake,
                    'lease_count':len(self._leases), 'ttl_seconds':ttl_seconds if active else 0}

    def _run(self):
        try:
            with self._condition:
                while not self._stopping:
                    now = self._clock()
                    self._leases = {k:v for k,v in self._leases.items() if v > now}
                    self._released = {k:v for k,v in self._released.items() if v > now}
                    wanted = bool(self._leases)
                    if wanted != self._awake or self._error:
                        try:
                            self._set_state(wanted)
                            self._awake, self._error = wanted, ''
                        except Exception as exc:
                            self._error = sanitise_error(exc)
                    self._applied = self._revision
                    self._condition.notify_all()
                    self._condition.wait(timeout=2)
        finally:
            if self._awake:
                self._set_state(False)

    def close(self):
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        self._worker.join(timeout=5)


class DesktopCodexService:
    def __init__(self, codex_exe: str | None = None):
        self.codex_exe = codex_exe or locate_codex_exe()
        self.app_server = CodexAppServer(self.codex_exe)
        self.desktop_client = CodexDesktopClient()
        self.display_awake = DisplayAwakeLeases()
        self._live_threads: dict[str, dict] = {}
        self._owned_thread_ids: set[str] = set()
        self.resume_path = Path(__file__).with_name('desktop-resume.sqlite3')

    def _remember_thread(self, item: object) -> dict:
        safe = self._safe_thread(item if isinstance(item, dict) else {})
        thread_id = str(safe.get("id") or "")
        if thread_id:
            live_threads = getattr(self, "_live_threads", None)
            if live_threads is None:
                live_threads = {}
                self._live_threads = live_threads
            live_threads[thread_id] = safe
        return safe

    def _run_cli(self, arguments: list[str], timeout: int = 45) -> None:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                [self.codex_exe, *arguments],
                cwd=os.environ.get("TEMP") or str(Path.home()),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                creationflags=creation_flags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise BridgeError("Codex desktop command timed out") from exc
        if completed.returncode != 0:
            detail = decode_process_text(completed.stderr or completed.stdout)
            raise BridgeError(sanitise_error(detail or "Codex desktop command failed"))

    @staticmethod
    def _open_thread_uri(thread_id: str) -> None:
        if not hasattr(os, "startfile"):
            raise BridgeError("Windows desktop activation is unavailable")
        os.startfile(f"codex://threads/{thread_id}")  # type: ignore[attr-defined]

    @staticmethod
    def _safe_thread(item: dict) -> dict:
        return {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or "")[:180],
            "preview": str(item.get("preview") or "")[:240],
            "cwd": str(item.get("cwd") or "")[:600],
            "status": item.get("status") or {},
            "updatedAt": item.get("updatedAt"),
            "recencyAt": item.get("recencyAt"),
        }

    def list_threads(self, query: object = "", cwd: object = "", limit: object = 20) -> dict:
        try:
            page_size = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError) as exc:
            raise BridgeError("limit must be an integer") from exc
        params: dict[str, Any] = {
            "archived": False,
            "limit": 100,
            "sortKey": "recency_at",
            "sortDirection": "desc",
            "useStateDbOnly": True,
        }
        cwd_value = str(cwd or "").strip()
        if cwd_value:
            params["cwd"] = validate_windows_directory(cwd_value)
        result = self.app_server.request("thread/list", params)
        indexed = [item for item in result.get("data") or [] if isinstance(item, dict)]
        native_threads = {}
        native_error = ""
        desktop_client = getattr(self, "desktop_client", None)
        if desktop_client and indexed:
            try:
                desktop = desktop_client.call_tool("list_threads", {"limit": 50}, indexed[0]["id"])
                for item in (desktop.get("pinnedThreads") or []) + (desktop.get("threads") or []):
                    if item.get("kind") == "codex" and item.get("hostId", "local") == "local":
                        native_threads[item["id"]] = item
                indexed_ids = {item.get("id") for item in indexed}
                for thread_id, item in native_threads.items():
                    if thread_id not in indexed_ids and (not cwd_value or normalise_search(item.get("cwd")) == normalise_search(cwd_value)):
                        indexed.append({**item, "name": item.get("title", "")})
            except BridgeError as exc:
                native_error = sanitise_error(exc)
        needle = normalise_search(query)
        values = []
        for item in indexed:
            safe = self._remember_thread(item)
            native = native_threads.get(safe["id"])
            owned = self.app_server.turn_state(safe["id"])
            if owned.get("active"):
                safe.update(status={"type": "active"}, active=True, phase="running", status_source="bridge_app_server")
            elif native:
                state = native.get("status") or "unknown"
                state = state.get("type", "unknown") if isinstance(state, dict) else str(state)
                safe.update(name=str(native.get("title") or safe["name"])[:180],
                            status={"type": state}, active=state == "active",
                            phase="running" if state == "active" else state, status_source="desktop_app")
            else:
                safe.update(active=None, phase="unknown", status_source="history_only")
            safe["status_known"] = safe["active"] is not None
            haystack = normalise_search(" ".join((safe["name"], safe["preview"], safe["cwd"])))
            if needle and needle not in haystack:
                continue
            values.append(safe)
            if len(values) >= page_size:
                break
        return {
            "threads": values, "count": len(values),
            "running_count": sum(item["active"] is True for item in values),
            "unknown_count": sum(item["active"] is None for item in values),
            "status_error": native_error,
            "status_note": "active 为实时运行状态；null/unknown 或历史接口的 notLoaded 不代表任务已停止，不能据此回答没有任务运行。",
        }

    def _thread(self, thread_id: object) -> dict:
        validated = validate_uuid(thread_id)
        cached = getattr(self, "_live_threads", {}).get(validated)
        if isinstance(cached, dict):
            return dict(cached)
        result = self.list_threads(limit=100)
        for item in result["threads"]:
            if item["id"] == validated:
                return item
        try:
            live = self.app_server.request(
                "thread/read",
                {"threadId": validated, "includeTurns": False},
                timeout=30,
            )
        except CodexProtocolError:
            live = {}
        thread = live.get("thread") if isinstance(live, dict) else None
        if isinstance(thread, dict) and str(thread.get("id") or "") == validated:
            return self._safe_thread(thread)
        raise BridgeError("Codex desktop thread was not found")

    def _read_thread(self, thread_id: str) -> dict:
        try:
            result = self.app_server.request(
                "thread/read",
                {"threadId": thread_id, "includeTurns": True},
                timeout=30,
            )
        except CodexProtocolError:
            return {}
        thread = result.get("thread")
        return thread if isinstance(thread, dict) else {}

    def _status_snapshot(self, item: dict) -> dict:
        thread_id = str(item.get("id") or "")
        event_state = self.app_server.turn_state(thread_id)
        status_source = "bridge_app_server"
        status_error = ""
        desktop_client = getattr(self, "desktop_client", None)
        thread = None
        if desktop_client and not event_state.get("active"):
            try:
                native = desktop_client.call_tool("read_thread", {
                    "threadId": thread_id, "hostId": "local", "turnLimit": 5,
                    "includeOutputs": False, "maxOutputCharsPerItem": MAX_STATUS_TEXT_CHARS,
                }, thread_id)
                native_thread = native.get("thread") or {}
                if native_thread.get("id") != thread_id:
                    raise BridgeError("Codex desktop returned a different thread")
                thread = {**native_thread, "name": native_thread.get("title") or item.get("name", ""),
                          "turns": list(reversed(native.get("turns") or []))}
                status_source = "desktop_app"
            except BridgeError as exc:
                status_source = "history_only"
                status_error = sanitise_error(exc)
        if thread is None:
            thread = self._read_thread(thread_id)
        elif any(not turn.get("items") for turn in thread.get("turns", []) if isinstance(turn, dict)):
            # The desktop history cache can expose a new turn before its items.
            # Fill content for the exact same turn from storage, never its status:
            # a different app-server labels a desktop-owned live turn interrupted.
            try:
                persisted = self._read_thread(thread_id)
            except BridgeError:
                persisted = {}
            persisted_turns = {turn.get("id"): turn for turn in persisted.get("turns", []) if isinstance(turn, dict)}
            for turn in thread.get("turns", []):
                if isinstance(turn, dict) and not turn.get("items"):
                    turn["items"] = persisted_turns.get(turn.get("id"), {}).get("items", [])
        turns = thread.get("turns") if isinstance(thread.get("turns"), list) else []
        latest = next((turn for turn in reversed(turns) if isinstance(turn, dict)), {})
        latest_safe = safe_turn(latest)
        recent_turns = []
        for recent in turns[-5:]:
            if not isinstance(recent, dict):
                continue
            public_turn = safe_turn(recent)
            public_turn["latest_commentary"] = select_agent_text(recent, commentary=True)[:4000]
            public_turn["final_response"] = select_agent_text(recent)[:MAX_STATUS_TEXT_CHARS]
            recent_turns.append(public_turn)
        event_turn = {
            "id": str(event_state.get("turn_id") or "")[:80],
            "status": str(event_state.get("status") or "")[:40],
            "error": sanitise_error(event_state.get("error")) if event_state.get("error") else "",
            "revision": event_state.get("revision", 0),
            "updated_at": event_state.get("updated_at"),
        } if event_state else {}

        use_event = status_source != "desktop_app" and bool(event_state) and (
            bool(event_state.get("active"))
            or not latest_safe.get("id")
            or event_state.get("turn_id") == latest_safe.get("id")
        )
        selected_id = str(
            (event_state.get("turn_id") if use_event else latest_safe.get("id")) or ""
        )
        selected_status = str(
            (event_state.get("status") if use_event else latest_safe.get("status")) or ""
        )
        active = bool(event_state.get("active")) if use_event else turn_is_active(selected_status)
        error = (
            str(event_state.get("error") or "")
            if use_event
            else str(latest_safe.get("error") or "")
        )
        commentary = (
            str(event_state.get("latest_commentary") or "")
            if use_event
            else select_agent_text(latest, commentary=True)
        )
        final_response = (
            str(event_state.get("final_response") or "")
            if use_event
            else select_agent_text(latest)
        )
        status_key = normalise_turn_status(selected_status)
        if active:
            phase = "running"
        elif status_key in TERMINAL_TURN_STATUSES:
            phase = status_key
        else:
            phase = "idle"
        if status_source == "desktop_app" and (thread.get("status") or {}).get("type") == "active":
            active, phase = True, "running"
            if not turn_is_active(selected_status):
                selected_status = "inProgress"
                # The desktop can start a turn before its history is visible.
                selected_id, final_response = "", ""
        if status_source == "history_only" and not use_event:
            active, phase, selected_status = None, "unknown", "unknown"
            final_response = ""
        pending_count = len(self.app_server.pending_approvals(thread_id))
        revision = ":".join(
            str(value or "")
            for value in (
                selected_id,
                selected_status,
                latest_safe.get("item_count"),
                event_state.get("revision", 0),
                thread.get("updatedAt") or item.get("updatedAt"),
            )
        )
        safe_item = self._safe_thread(thread or item)
        if not safe_item.get("id"):
            safe_item = item
        return {
            "active": active,
            "status_source": status_source,
            "status_known": active is not None,
            "status_error": status_error,
            "network_retryable": bool(event_state.get('network_retryable')) if use_event else bool(latest_safe.get('network_retryable')),
            "phase": phase,
            "turn_id": selected_id,
            "turn_status": selected_status,
            "latest_commentary": commentary[:MAX_STATUS_TEXT_CHARS],
            "final_response": final_response[:MAX_STATUS_TEXT_CHARS],
            "error": sanitise_error(error) if error else "",
            "pending_approval_count": pending_count,
            "revision": revision,
            "status": safe_item.get("status") or item.get("status") or {},
            "latest_turn": latest_safe,
            "recent_turns": recent_turns,
            "bridge_turn": event_turn,
            "thread": safe_item,
        }

    def open_thread(self, thread_id: object) -> dict:
        item = self._thread(thread_id)
        self._open_thread_uri(item["id"])
        return {"opened": True, "thread": item}

    def _start_turn(
        self,
        thread_id: str,
        message: str,
        model: str | None,
        effort: str | None,
    ) -> dict:
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": message}],
        }
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        result = self.app_server.request("turn/start", params, timeout=45)
        turn = result.get("turn")
        if not isinstance(turn, dict) or not turn.get("id"):
            raise BridgeError("Codex desktop turn did not start")
        self.app_server.record_started_turn(thread_id, turn)
        return turn

    def send_message(
        self,
        thread_id: object,
        message: object,
        model: object = None,
        reasoning_effort: object = None,
        open_window: object = True,
    ) -> dict:
        item = self._thread(thread_id)
        text = str(message or "").strip()
        if not text:
            raise BridgeError("message is required")
        if len(text) > MAX_MESSAGE_CHARS:
            raise BridgeError("message is too long")
        model_value, effort_value = validate_model_effort(model, reasoning_effort)
        if bool(open_window):
            self._open_thread_uri(item["id"])
            time.sleep(1)
        desktop_client = getattr(self, "desktop_client", None)
        bridge_owns_thread = bool(self.app_server.turn_state(item["id"])) or item["id"] in getattr(self, "_owned_thread_ids", set())
        if desktop_client and not bridge_owns_thread:
            arguments = {"threadId": item["id"], "hostId": "local", "prompt": text}
            if model is not None and str(model).strip():
                arguments["model"] = model_value
            if reasoning_effort is not None and str(reasoning_effort).strip():
                arguments["thinking"] = effort_value
            delivery = desktop_client.call_tool("send_message_to_thread", arguments, item["id"])
            try:
                snapshot = self._status_snapshot(item)
            except BridgeError:
                snapshot = {}
            turn = {"id": snapshot["turn_id"], "status": snapshot.get("turn_status", "")} if snapshot.get("status_known") and snapshot.get("turn_id") else None
            return {"queued": True, "opened": bool(open_window), "thread": item,
                    "turn": turn, "status_source": "desktop_app", "delivery": delivery}
        snapshot = self._status_snapshot(item)
        active_turn_id = str(snapshot.get("turn_id") or "")
        if snapshot.get("active") and active_turn_id:
            try:
                steered = self.app_server.request(
                    "turn/steer",
                    {
                        "threadId": item["id"],
                        "expectedTurnId": active_turn_id,
                        "input": [{"type": "text", "text": text}],
                    },
                    timeout=45,
                )
            except CodexProtocolError:
                refreshed = self._status_snapshot(item)
                if refreshed.get("active"):
                    raise
            else:
                turn = {
                    "id": str(steered.get("turnId") or active_turn_id),
                    "status": "inProgress",
                }
                self.app_server.record_started_turn(item["id"], turn)
                return {
                    "queued": True,
                    "steered": True,
                    "opened": bool(open_window),
                    "thread": item,
                    "turn": turn,
                }
        self.app_server.request("thread/resume", {"threadId": item["id"]}, timeout=45)
        turn = self._start_turn(item["id"], text, model_value, effort_value)
        return {
            "queued": True,
            "steered": False,
            "opened": bool(open_window),
            "thread": item,
            "turn": turn,
        }

    def resume_network_turn(self, thread_id, expected_turn_id, request_id):
        thread_id, expected_turn_id, request_id = map(validate_uuid, (thread_id, expected_turn_id, request_id))
        def permitted(snapshot):
            return (snapshot.get('status_known') is True and snapshot.get('status_source') == 'desktop_app'
                    and snapshot.get('active') is False and snapshot.get('turn_id') == expected_turn_id
                    and snapshot.get('turn_status') == 'failed' and snapshot.get('network_retryable') is True
                    and snapshot.get('pending_approval_count') == 0)
        with closing(sqlite3.connect(self.resume_path, timeout=15)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS resume_attempts (thread_id TEXT, turn_id TEXT, request_id TEXT UNIQUE, status TEXT, created_at REAL, PRIMARY KEY(thread_id,turn_id))')
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT request_id,status FROM resume_attempts WHERE thread_id=? AND turn_id=?', (thread_id, expected_turn_id)).fetchone()
            if old:
                return {'request_id': old[0], 'status': 'unknown' if old[1] == 'sending' else old[1], 'duplicate': True}
            if not permitted(self.thread_status(thread_id)):
                return {'request_id': request_id, 'status': 'skipped', 'reason': 'state_changed_or_not_network_failure'}
            db.execute('INSERT INTO resume_attempts VALUES(?,?,?,?,?)', (thread_id,expected_turn_id,request_id,'sending',time.time()))
        status = 'unknown'
        try:
            # Re-read immediately before dispatch. Never steer a newer user turn.
            if not permitted(self.thread_status(thread_id)):
                status = 'skipped'
            else:
                self.desktop_client.call_tool('send_message_to_thread', {
                    'threadId': thread_id, 'hostId': 'local',
                    'prompt': '继续工作。上一轮因网络连接失败中断；先核对已执行的操作和产物，再继续尚未完成的目标，不要重复结果未确认的外部操作。保留用户最新范围和截止时间；若已完成或用户要求停止，就汇报状态。',
                }, thread_id)
                status = 'confirmed'
        except Exception:
            # A disconnect cannot establish whether the message was accepted.
            status = 'unknown'
        with closing(sqlite3.connect(self.resume_path, timeout=15)) as db, db:
            db.execute('UPDATE resume_attempts SET status=? WHERE thread_id=? AND turn_id=?', (status,thread_id,expected_turn_id))
        return {'request_id': request_id, 'status': status, 'duplicate': False}

    def create_thread(
        self,
        project_path: object,
        message: object = "",
        model: object = None,
        reasoning_effort: object = None,
        open_window: object = True,
    ) -> dict:
        cwd = validate_windows_directory(project_path)
        text = str(message or "").strip()
        if len(text) > MAX_MESSAGE_CHARS:
            raise BridgeError("message is too long")
        model_value, effort_value = validate_model_effort(model, reasoning_effort)
        params: dict[str, Any] = {
            "cwd": cwd,
            "approvalPolicy": "on-request",
            "approvalsReviewer": "user",
            "ephemeral": False,
            "sandbox": "workspace-write",
            "threadSource": "user",
        }
        if model_value:
            params["model"] = model_value
        result = self.app_server.request("thread/start", params)
        thread = self._safe_thread(result.get("thread") or {})
        thread_id = validate_uuid(thread.get("id"))
        thread["id"] = thread_id
        self._remember_thread(thread)
        if not hasattr(self, "_owned_thread_ids"):
            self._owned_thread_ids = set()
        self._owned_thread_ids.add(thread_id)
        if bool(open_window):
            self._open_thread_uri(thread_id)
            time.sleep(1)
        turn = self._start_turn(thread_id, text, model_value, effort_value) if text else None
        return {
            "created": True,
            "queued": bool(text),
            "opened": bool(open_window),
            "thread": thread,
            "turn": turn,
        }

    def list_approvals(self, thread_id: object = None) -> dict:
        validated = validate_uuid(thread_id) if thread_id else None
        approvals = self.app_server.pending_approvals(validated)
        return {"approvals": approvals, "count": len(approvals)}

    def respond_approval(self, approval_id: object, decision: object) -> dict:
        return self.app_server.resolve_approval(approval_id, decision)

    def thread_status(self, thread_id: object) -> dict:
        item = self._thread(thread_id)
        return self._status_snapshot(item)

    def archive_thread(self, thread_id: object) -> dict:
        item = self._thread(thread_id)
        try:
            self.app_server.request(
                "thread/archive",
                {"threadId": item["id"]},
                timeout=20,
            )
        except BridgeError:
            # A bounded app-server timeout restarts that child, which also unloads
            # the target.  The fixed CLI action is then a safe compatibility path
            # for older Windows Codex builds.
            self._run_cli(["archive", item["id"]])
        getattr(self, "_live_threads", {}).pop(item["id"], None)
        return {"archived": True, "deleted": False, "thread": item}

    def capture_screenshot(self) -> dict:
        script = Path(__file__).with_name("capture_screen.ps1")
        if not script.is_file():
            raise BridgeError("desktop screenshot helper is missing")
        powershell = (
            Path(os.environ.get("WINDIR") or r"C:\Windows")
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        if not powershell.is_file():
            raise BridgeError("Windows PowerShell is unavailable")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with tempfile.TemporaryDirectory(prefix="qq-desktop-screenshot-") as temp_dir:
            output = Path(temp_dir) / "desktop.jpg"
            try:
                completed = subprocess.run(
                    [
                        str(powershell),
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script),
                        "-OutputPath",
                        str(output),
                    ],
                    cwd=str(script.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                    creationflags=creation_flags,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise BridgeError("desktop screenshot timed out") from exc
            if completed.returncode != 0:
                detail = decode_process_text(completed.stderr or completed.stdout)
                raise BridgeError(sanitise_error(detail or "desktop screenshot failed"))
            try:
                raw = output.read_bytes()
            except OSError as exc:
                raise BridgeError("desktop screenshot was not created") from exc
        if not raw.startswith(b"\xff\xd8\xff"):
            raise BridgeError("desktop screenshot is not a JPEG image")
        if not raw or len(raw) > MAX_SCREENSHOT_BYTES:
            raise BridgeError("desktop screenshot exceeds the size limit")
        dimensions = decode_process_text(completed.stdout).strip()
        if not re.fullmatch(r"[1-9]\d{0,5}x[1-9]\d{0,5}", dimensions):
            dimensions = "unknown"
        return {
            "captured": True,
            "mime_type": "image/jpeg",
            "dimensions": dimensions,
            "size": len(raw),
            "captured_at": int(time.time()),
            "image_base64": base64.b64encode(raw).decode("ascii"),
        }

    def search_projects(self, query: object, limit: object = 10) -> dict:
        needle = normalise_search(query)
        if len(needle) < 2:
            raise BridgeError("query must contain at least two characters")
        try:
            result_limit = max(1, min(int(limit or 10), 20))
        except (TypeError, ValueError) as exc:
            raise BridgeError("limit must be an integer") from exc
        thread_page = self.list_threads(limit=100)
        threads = thread_page["threads"]
        roots = self._search_roots(threads)
        deadline = time.monotonic() + 18
        visited = 0
        candidates: dict[str, dict] = {}
        for root, max_depth in roots:
            if time.monotonic() >= deadline or visited >= 20_000:
                break
            for directory in self._walk_directories(root, max_depth):
                visited += 1
                if time.monotonic() >= deadline or visited >= 20_000:
                    break
                try:
                    names = {entry.name for entry in os.scandir(directory)}
                except OSError:
                    continue
                if not names.intersection(PROJECT_MARKERS):
                    continue
                score = 0
                path_text = normalise_search(str(directory))
                if needle in path_text:
                    score += 100
                if self._project_metadata_matches(directory, needle, deadline):
                    score += 80
                if score <= 0:
                    continue
                key = os.path.normcase(os.path.abspath(directory))
                related = [item for item in threads if os.path.normcase(item["cwd"]) == key]
                score += 40 if related else 0
                existing = candidates.get(key)
                if existing is None or score > existing["score"]:
                    candidates[key] = {
                        "path": str(Path(directory).resolve()),
                        "name": Path(directory).name,
                        "score": score,
                        "threads": related,
                    }
        values = sorted(
            candidates.values(),
            key=lambda item: (item["score"], max((t.get("recencyAt") or 0 for t in item["threads"]), default=0)),
            reverse=True,
        )[:result_limit]
        return {"projects": values, "count": len(values), "truncated": time.monotonic() >= deadline}

    def _search_roots(self, threads: list[dict]) -> list[tuple[str, int]]:
        configured = [item.strip() for item in os.environ.get("QQ_DESKTOP_SEARCH_ROOTS", "").split(";") if item.strip()]
        values: list[tuple[str, int]] = []
        for item in threads:
            cwd = str(item.get("cwd") or "")
            if os.path.isdir(cwd):
                values.append((cwd, 1))
        for root in configured:
            if os.path.isdir(root):
                values.append((root, 5))
        home = Path.home()
        for root in (home / "Desktop", home / "Documents", home / "Downloads"):
            if root.is_dir():
                values.append((str(root), 5))
        for drive in self._fixed_drives():
            for name in ("Downloads", "Projects", "Code", "src", "友情"):
                root = Path(drive) / name
                if root.is_dir():
                    values.append((str(root), 5))
            values.append((drive, 3))
        deduplicated: list[tuple[str, int]] = []
        seen: set[str] = set()
        for path, depth in values:
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                deduplicated.append((path, depth))
        return deduplicated

    @staticmethod
    def _fixed_drives() -> list[str]:
        if os.name != "nt":
            return []
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        return [f"{chr(65 + index)}:\\" for index in range(26) if mask & (1 << index)]

    @staticmethod
    def _walk_directories(root: str, max_depth: int):
        root_path = os.path.abspath(root)
        root_depth = root_path.rstrip("\\/").count(os.sep)
        for current, directories, _ in os.walk(root_path, topdown=True, followlinks=False):
            depth = current.rstrip("\\/").count(os.sep) - root_depth
            directories[:] = [
                name
                for name in directories
                if name.casefold() not in SKIP_DIRECTORY_NAMES and not name.startswith(".")
            ]
            if depth >= max_depth:
                directories[:] = []
            yield current

    @staticmethod
    def _project_metadata_matches(project: str, needle: str, deadline: float) -> bool:
        checked = 0
        root_depth = project.rstrip("\\/").count(os.sep)
        for current, directories, files in os.walk(project, topdown=True, followlinks=False):
            depth = current.rstrip("\\/").count(os.sep) - root_depth
            directories[:] = [
                name
                for name in directories
                if name.casefold() not in SKIP_DIRECTORY_NAMES and not name.startswith(".")
            ]
            if depth >= 3:
                directories[:] = []
            for name in files:
                if time.monotonic() >= deadline or checked >= 180:
                    return False
                path = Path(current) / name
                if path.suffix.casefold() not in TEXT_METADATA_SUFFIXES and name not in PROJECT_MARKERS:
                    continue
                checked += 1
                try:
                    if path.stat().st_size > 256 * 1024:
                        continue
                    raw = path.read_bytes()[:256 * 1024]
                except OSError:
                    continue
                text = decode_process_text(raw)
                if needle in normalise_search(f"{name} {text}"):
                    return True
        return False

    def dispatch(self, payload: dict) -> dict:
        action = str(payload.get("action") or "")
        if action == 'monitor_keep_awake':
            return self.display_awake.update(payload.get('lease_id'), payload.get('active'), payload.get('ttl_seconds', 180))
        if action == "capture_screenshot":
            return self.capture_screenshot()
        if action == "list_threads":
            return self.list_threads(payload.get("query"), payload.get("cwd"), payload.get("limit"))
        if action == "search_projects":
            return self.search_projects(payload.get("query"), payload.get("limit"))
        if action == "open_thread":
            return self.open_thread(payload.get("thread_id"))
        if action == "send_message":
            return self.send_message(
                payload.get("thread_id"),
                payload.get("message"),
                payload.get("model"),
                payload.get("reasoning_effort"),
                payload.get("open_window", True),
            )
        if action == 'resume_network_turn':
            return self.resume_network_turn(payload.get('thread_id'), payload.get('expected_turn_id'), payload.get('request_id'))
        if action == "create_thread":
            return self.create_thread(
                payload.get("project_path"),
                payload.get("message"),
                payload.get("model"),
                payload.get("reasoning_effort"),
                payload.get("open_window", True),
            )
        if action == "list_approvals":
            return self.list_approvals(payload.get("thread_id"))
        if action == "respond_approval":
            return self.respond_approval(payload.get("approval_id"), payload.get("decision"))
        if action == "thread_status":
            return self.thread_status(payload.get("thread_id"))
        if action == "archive_thread":
            return self.archive_thread(payload.get("thread_id"))
        raise BridgeError("unsupported desktop Codex action")


class DesktopBridgeHandler(BaseHTTPRequestHandler):
    server_version = "QQDesktopCodexBridge/1.0"

    def log_message(self, _format: str, *_args) -> None:
        return

    @property
    def bridge_server(self):
        return self.server

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "desktop-codex-bridge"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/v1/action":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {self.bridge_server.bridge_token}"
        if not hmac.compare_digest(supplied, expected):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request size"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise BridgeError("request body must be an object")
            result = self.bridge_server.desktop_service.dispatch(payload)
            self._send_json(HTTPStatus.OK, {"ok": True, "result": result})
        except BridgeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": sanitise_error(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": sanitise_error(exc)})


class DesktopBridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, bridge_token: str, desktop_service: DesktopCodexService):
        super().__init__(address, DesktopBridgeHandler)
        self.bridge_token = bridge_token
        self.desktop_service = desktop_service


def main() -> int:
    load_local_environment()
    token = os.environ.get("QQ_DESKTOP_BRIDGE_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("QQ_DESKTOP_BRIDGE_TOKEN is missing or too short")
    try:
        port = int(os.environ.get("QQ_DESKTOP_BRIDGE_PORT", str(BRIDGE_PORT)))
    except ValueError as exc:
        raise SystemExit("QQ_DESKTOP_BRIDGE_PORT is invalid") from exc
    if not 1024 <= port <= 65535:
        raise SystemExit("QQ_DESKTOP_BRIDGE_PORT is outside the allowed range")
    service = DesktopCodexService()
    server = DesktopBridgeServer((BRIDGE_HOST, port), token, service)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        service.display_awake.close()
        service.app_server.close()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--desktop-native-request"]:
        try:
            native_input = json.loads(sys.stdin.buffer.read(MAX_NATIVE_FRAME_BYTES))
            native_result = native_pipe_request(native_input["paths"], native_input["request"])
            sys.stdout.buffer.write(json.dumps(native_result, ensure_ascii=False).encode("utf-8"))
        except Exception as exc:
            sys.stderr.buffer.write(sanitise_error(exc).encode("utf-8"))
            raise SystemExit(1)
        raise SystemExit(0)
    raise SystemExit(main())
