"""Private, bounded Responses adapter for the server's official Codex account.

The QQ workers only know this service's local credential. Official credentials
and the authenticated egress proxy remain outside all worker environments.
There are deliberately no redirects, upstream retries, or client routing knobs.
"""
from __future__ import annotations

import asyncio
import hmac
import inspect
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import quote
import uuid

import aiohttp
from aiohttp import web


MODEL = "gpt-6-astra"
UPSTREAM = "https://chatgpt.com/backend-api/codex/responses"
MAX_FRAME = 8 * 1024 * 1024
MAX_STREAM = 64 * 1024 * 1024
FORBIDDEN_FIELDS = frozenset({
    "headers", "base_url", "baseUrl", "api_key", "apiKey", "access_token",
    "authorization", "Authorization", "upstream_url", "upstreamUrl", "url",
    "proxy", "proxy_url", "chatgpt_account_id", "chatgptAccountId",
})


class AdapterFailure(Exception):
    """Contains only a public, fixed error code, never an upstream exception."""

    def __init__(self, code: str, status: int = 502):
        self.code, self.status = code, status
        super().__init__(code)


def load_auth(path: str | Path) -> dict[str, str]:
    """Called per request so an external, serialized refresher can replace it."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    tokens = data.get("tokens") or {}
    access, account = tokens.get("access_token"), tokens.get("account_id")
    if data.get("auth_mode") != "chatgpt" or not all(
        isinstance(value, str) and value and not re.search(r"[\r\n]", value)
        for value in (access, account)
    ):
        raise AdapterFailure("ACCOUNT_UNAVAILABLE", 503)
    return {"access_token": access, "account_id": account}


def load_proxy(path: str | Path) -> str:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    token = config.get("token")
    if not isinstance(token, str) or len(token) < 24:
        raise ValueError("egress credential is missing")
    # Ignore any configurable endpoint: credentials can only go to our loopback
    # egress service, never to a client-controlled server or a direct fallback.
    return "http://codex:" + quote(token, safe="") + "@127.0.0.1:17891"


def safe_error(code: str, status: int = 502) -> web.Response:
    return web.json_response({"error": {"code": code, "message": code}}, status=status)


def error_class(exc: Exception, phase: str) -> str:
    """Fixed categories only: exception messages can contain credentials."""
    if phase == "downstream" and isinstance(exc, (ConnectionError, aiohttp.ClientError, asyncio.TimeoutError)):
        return "client_disconnect"
    if isinstance(exc, AdapterFailure):
        if exc.code == "ADAPTER_BUSY":
            return "queue_timeout"
        if exc.code == "ACCOUNT_UNAVAILABLE":
            return "account_unavailable"
        if exc.code == "UPSTREAM_HTTP_ERROR":
            return "upstream_http_error"
        if exc.code == "UPSTREAM_TERMINAL_FAILURE":
            return "upstream_terminal_failure"
        if exc.code.startswith(("UPSTREAM_", "INVALID_UPSTREAM_")):
            return "upstream_protocol_error"
        return "invalid_request"
    # aiohttp split these subclasses in recent versions; never inspect str(exc).
    if type(exc).__name__ == "SocketTimeoutError" and isinstance(exc, aiohttp.ServerTimeoutError):
        return "upstream_read_timeout"
    if type(exc).__name__ == "ConnectionTimeoutError" and isinstance(exc, aiohttp.ServerTimeoutError):
        return "upstream_connect_timeout"
    if isinstance(exc, aiohttp.ServerTimeoutError) and phase == "upstream_read":
        return "upstream_read_timeout"
    if isinstance(exc, asyncio.TimeoutError):
        return "account_timeout" if phase == "account" else "upstream_timeout"
    if isinstance(exc, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError)):
        return "upstream_connection_error"
    return "account_unavailable" if phase == "account" else "internal_error"


def failure_frame(code: str, request_id: str) -> bytes:
    # A real failure, never a completion or an upstream-supplied error body.
    event = {"type": "response.failed", "response": {
        "id": "resp_adapter_failure_" + request_id.replace("-", ""),
        "object": "response", "status": "failed", "output": [],
        "error": {"code": code.lower(), "message": code},
    }}
    return b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n\n"


def write_audit(path: str | None, item: dict[str, Any]) -> None:
    if not path:
        return
    # Explicit projection prevents future request/context fields leaking here.
    allowed = ("requestId", "model", "effort", "tier", "returnedTier", "upstreamStatus", "terminal", "durationMs",
               "errorClass", "eventCount", "byteCount", "lastUpstreamEventElapsedMs")
    line = json.dumps({key: item.get(key) for key in allowed}, separators=(",", ":")) + "\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(line)
    except OSError:
        # Audit failure must not trigger replay, and exception details could
        # contain private filesystem information. Readiness checks own alerting.
        pass


def prepare_payload(value: Any, tier: str) -> tuple[dict[str, Any], bool]:
    if not isinstance(value, dict) or value.get("model") != MODEL:
        raise AdapterFailure("MODEL_NOT_ALLOWED", 400)
    if FORBIDDEN_FIELDS.intersection(value):
        raise AdapterFailure("CLIENT_ROUTING_NOT_ALLOWED", 400)
    if "stream" in value and not isinstance(value["stream"], bool):
        raise AdapterFailure("INVALID_STREAM", 400)
    if not isinstance(value.get("reasoning", {}), dict):
        raise AdapterFailure("INVALID_REASONING", 400)
    if "instructions" in value and not isinstance(value["instructions"], str):
        raise AdapterFailure("INVALID_INSTRUCTIONS", 400)
    result = dict(value)
    # The ChatGPT Codex endpoint does not accept the public API's token cap.
    # Execution deadlines and byte limits bound this account-backed adapter.
    result.pop("max_output_tokens", None)
    result["reasoning"] = {**value.get("reasoning", {}), "effort": "high"}
    result.update(model=MODEL, service_tier=tier, store=False, stream=True)
    result.setdefault("instructions", "")
    return result, value.get("stream", False)


def inspect_frame(raw: bytes) -> dict[str, Any] | None:
    """Validate SSE without modifying tool names, namespaces, or opaque data."""
    lines = raw.splitlines()
    content = b"\n".join(line[5:].lstrip(b" ") for line in lines if line.startswith(b"data:"))
    if not content or content == b"[DONE]":
        return None
    try:
        event = json.loads(content)
    except (UnicodeError, ValueError):
        raise AdapterFailure("INVALID_UPSTREAM_EVENT") from None
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise AdapterFailure("INVALID_UPSTREAM_EVENT")
    if event["type"] in ("error", "response.failed", "response.incomplete"):
        # Upstream error messages may echo authentication/account headers.
        # Never pass those bodies through to the public caller.
        raise AdapterFailure("UPSTREAM_TERMINAL_FAILURE")
    if event["type"] == "response.completed":
        response = event.get("response")
        if not isinstance(response, dict) or response.get("status") != "completed":
            raise AdapterFailure("INVALID_UPSTREAM_COMPLETION")
        if response.get("model") not in (None, MODEL):
            raise AdapterFailure("UPSTREAM_MODEL_MISMATCH")
    return event


def create_app(config: dict[str, Any], *, auth_loader=None, session_factory=None) -> web.Application:
    token = Path(config["tokenFile"]).read_text(encoding="utf-8").strip()
    if len(token) < 32 or re.search(r"\s", token):
        raise ValueError("a strong dedicated adapter credential is required")
    if config.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("the official adapter must only bind loopback")
    if config.get("model", MODEL) != MODEL:
        raise ValueError("only the verified official model is enabled")
    tier = config.get("serviceTier", "priority")
    if tier not in ("fast", "priority"):
        raise ValueError("the configured Fast service tier is invalid")
    proxy = load_proxy(config.get("proxyConfigFile", "/etc/codex-egress/client.json"))
    auth_path = config.get("authFile", "/root/.codex-official/auth.json")
    auth_loader = auth_loader or (lambda: load_auth(auth_path))
    session_factory = session_factory or aiohttp.ClientSession
    limit = config.get("concurrency", 2)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 4:
        raise ValueError("concurrency must be between one and four")
    gate = asyncio.Semaphore(limit)
    audit_file = config.get("auditFile")
    read_timeout = config.get("upstreamReadTimeout", 240)
    if isinstance(read_timeout, bool) or not isinstance(read_timeout, (int, float)) or not 15 <= read_timeout <= 270:
        raise ValueError("upstreamReadTimeout must be between 15 and 270 seconds")

    @web.middleware
    async def authenticate(request, handler):
        authorization = request.headers.get("Authorization", "")
        supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
        if len(request.headers.getall("Authorization", [])) != 1 or not hmac.compare_digest(supplied.encode(), token.encode()):
            return safe_error("AUTH_REQUIRED", 401)
        try:
            return await handler(request)
        except AdapterFailure as exc:
            return safe_error(exc.code, exc.status)
        except web.HTTPException:
            raise
        except Exception:
            # Never let aiohttp log an exception containing a proxy URL/token.
            return safe_error("ADAPTER_UNAVAILABLE", 503)

    async def health(request):
        return web.json_response({"status": "ready", "model": MODEL, "effort": "high", "tier": tier})

    async def models(request):
        return web.json_response({"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "openai"}]})

    async def responses(request):
        started = time.monotonic()
        audit = dict(requestId=str(uuid.uuid4()), model=MODEL, effort="high", tier=tier,
                     upstreamStatus=None, terminal="rejected", errorClass=None,
                     eventCount=0, byteCount=0, lastUpstreamEventElapsedMs=None)
        acquired = False
        output = None
        phase = "request"
        try:
            try:
                payload, want_stream = prepare_payload(await request.json(), tier)
            except (UnicodeError, ValueError):
                raise AdapterFailure("INVALID_JSON", 400) from None
            try:
                await asyncio.wait_for(gate.acquire(), timeout=30)
                acquired = True
            except asyncio.TimeoutError:
                raise AdapterFailure("ADAPTER_BUSY", 503) from None
            audit["terminal"] = "account_unavailable"
            phase = "account"
            credentials = auth_loader()
            if inspect.isawaitable(credentials):
                credentials = await asyncio.wait_for(credentials, timeout=30)
            if not isinstance(credentials, dict) or not all(
                isinstance(credentials.get(key), str) and credentials[key]
                and not re.search(r"[\r\n]", credentials[key])
                for key in ("access_token", "account_id")
            ):
                raise AdapterFailure("ACCOUNT_UNAVAILABLE", 503)
            headers = {
                "Authorization": "Bearer " + credentials["access_token"],
                "ChatGPT-Account-ID": credentials["account_id"],
                "Content-Type": "application/json", "Accept": "text/event-stream",
                "Originator": "codex_exec", "User-Agent": "codex_exec/0.162.1 (Ubuntu 24.4.0; x86_64) unknown (codex_exec; 0.162.1)",
            }
            audit["terminal"] = "upstream_unavailable"
            phase = "upstream_connect"
            timeout = aiohttp.ClientTimeout(total=1800, connect=30, sock_read=read_timeout)
            async with session_factory(timeout=timeout, trust_env=False) as http:
                async with http.post(UPSTREAM, json=payload, headers=headers, proxy=proxy,
                                     ssl=True, allow_redirects=False) as upstream:
                    audit["upstreamStatus"] = upstream.status
                    if upstream.status != 200:
                        audit["terminal"] = "upstream_http_error"
                        status = upstream.status if 400 <= upstream.status < 600 else 502
                        raise AdapterFailure("UPSTREAM_HTTP_ERROR", status)
                    # The authenticated Codex endpoint can omit Content-Type.
                    # Missing metadata is accepted only subject to the same strict
                    # bounded SSE parser and terminal validation below.
                    content_type = upstream.headers.get("Content-Type", "")
                    if content_type and "text/event-stream" not in content_type:
                        raise AdapterFailure("UPSTREAM_STREAM_REQUIRED")
                    if want_stream:
                        output = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                            "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
                        phase = "downstream"
                        await output.prepare(request)
                    phase = "upstream_read"
                    pending = bytearray()
                    total = 0
                    completed = None
                    terminal_frames = bytearray()
                    async for chunk in upstream.content.iter_chunked(16384):
                        total += len(chunk)
                        audit["byteCount"] = total
                        if total > MAX_STREAM:
                            raise AdapterFailure("UPSTREAM_RESPONSE_TOO_LARGE")
                        pending.extend(chunk)
                        while True:
                            boundary = re.search(br"\r?\n\r?\n", pending)
                            if not boundary:
                                break
                            end = boundary.end()
                            if end > MAX_FRAME:
                                raise AdapterFailure("UPSTREAM_EVENT_TOO_LARGE")
                            raw = bytes(pending[:end])
                            del pending[:end]
                            event = inspect_frame(raw)
                            if event is not None:
                                audit["eventCount"] += 1
                                audit["lastUpstreamEventElapsedMs"] = round((time.monotonic() - started) * 1000)
                            if completed is not None and event is not None:
                                raise AdapterFailure("UPSTREAM_EVENT_AFTER_COMPLETION")
                            if event and event["type"] == "response.completed":
                                completed = event["response"]
                                returned_tier = completed.get("service_tier")
                                audit["returnedTier"] = returned_tier if returned_tier in (
                                    "auto", "default", "priority", "fast", "flex", "scale"
                                ) else None
                            # Hold terminal bytes until clean EOF. A dropped
                            # connection must not advertise a false completion.
                            if completed is not None:
                                terminal_frames.extend(raw)
                            elif output is not None:
                                phase = "downstream"
                                await output.write(raw)
                                phase = "upstream_read"
                        if len(pending) > MAX_FRAME:
                            raise AdapterFailure("UPSTREAM_EVENT_TOO_LARGE")
                    if pending.strip() or completed is None:
                        raise AdapterFailure("UPSTREAM_TRUNCATED")
                    audit["terminal"] = "completed"
                    if output is not None:
                        phase = "downstream"
                        await output.write(terminal_frames)
                        await output.write_eof()
                        return output
                    return web.json_response(completed)
        except asyncio.CancelledError:
            audit["terminal"] = "cancelled"
            audit["errorClass"] = "cancelled"
            raise
        except Exception as exc:
            category = error_class(exc, phase)
            if output is not None and (request.transport is None or request.transport.is_closing()):
                category = "client_disconnect"
            audit["errorClass"] = category
            transport_failure = category in ("upstream_read_timeout", "upstream_connect_timeout",
                "upstream_timeout", "upstream_connection_error")
            code = exc.code if isinstance(exc, AdapterFailure) else category.upper() if transport_failure else "UPSTREAM_UNAVAILABLE"
            audit["terminal"] = code.lower()
            if output is not None:
                if transport_failure:
                    try:
                        await output.write(failure_frame(code, audit["requestId"]))
                        await output.write_eof()
                        return output
                    except (ConnectionError, aiohttp.ClientError, asyncio.TimeoutError):
                        audit["errorClass"] = "client_disconnect"
                output.force_close()
                if request.transport:
                    request.transport.close()
                return output
            if isinstance(exc, AdapterFailure):
                raise
            raise AdapterFailure(code) from None
        finally:
            if acquired:
                gate.release()
            audit["durationMs"] = round((time.monotonic() - started) * 1000)
            write_audit(audit_file, audit)

    app = web.Application(middlewares=[authenticate], client_max_size=48 * 1024 * 1024)
    app.router.add_get("/health", health)
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/responses", responses)
    return app


if __name__ == "__main__":
    # aiohttp access/error logging is not used: request URLs and exception reprs
    # are not suitable for this credential boundary. Audit is explicitly safe.
    logging.getLogger("aiohttp.server").disabled = True
    config_path = os.environ.get("QQ_OFFICIAL_ADAPTER_CONFIG", "/etc/qq-official-adapter/config.json")
    settings = json.loads(Path(config_path).read_text(encoding="utf-8"))
    from oauth_refresh import RefreshingAuthLoader
    loader = RefreshingAuthLoader(settings.get("authFile", "/root/.codex-official/auth.json"))
    web.run_app(create_app(settings, auth_loader=loader), host="127.0.0.1", port=6197, access_log=None, print=None)
