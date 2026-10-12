"""Real HTTP/SSE regression tests; all credentials and upstreams are synthetic."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


spec = importlib.util.spec_from_file_location("official_adapter", Path(__file__).resolve().parents[1] / "official_adapter.py")
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def frame(event, *, crlf=False):
    raw = b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n\n"
    return raw.replace(b"\n", b"\r\n") if crlf else raw


def complete(output=None):
    return dict(type="response.completed", response=dict(id="resp_test", status="completed",
        model=adapter.MODEL, output=output or [], service_tier="priority"))


class RoutedSession:
    """Replace only the network destination while recording production choices."""
    def __init__(self, owner, **options):
        self.owner = owner
        self.options = options
        self.http = aiohttp.ClientSession(**options)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.http.close()

    def post(self, url, **kwargs):
        self.owner.calls.append((url, kwargs, self.options))
        return self.http.post(self.owner.upstream.make_url("/responses"), json=kwargs["json"],
            headers=kwargs["headers"], allow_redirects=kwargs["allow_redirects"])


class OfficialAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.adapter_token = "adapter_secret_" + "A" * 40
        self.oauth = "official_oauth_" + "B" * 40
        self.account = "private-account-id"
        self.proxy_token = "egress_secret_" + "C" * 40
        (self.directory / "token").write_text(self.adapter_token)
        (self.directory / "proxy.json").write_text(json.dumps({"token": self.proxy_token, "endpoint": "http://attacker.invalid"}))
        self.auth_file = self.directory / "auth.json"
        self.write_auth()
        self.config = dict(tokenFile=str(self.directory / "token"), proxyConfigFile=str(self.directory / "proxy.json"),
            authFile=str(self.auth_file), auditFile=str(self.directory / "audit.jsonl"), serviceTier="priority")
        self.calls = []
        self.seen = []
        self.mode = "normal"
        self.events = frame(dict(type="response.created", response=dict(id="resp_test"))) + frame(complete())
        self.response_gate = asyncio.Event()
        self.active = self.max_active = 0

        async def handle(request):
            self.seen.append(dict(payload=await request.json(), headers=dict(request.headers)))
            if self.mode == "http_error":
                return web.Response(status=503, text=self.all_secrets())
            if self.mode == "redirect":
                raise web.HTTPFound("/secret-destination?token=" + self.oauth)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                if self.mode == "gated":
                    await self.response_gate.wait()
                output = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await output.prepare(request)
                for offset in range(0, len(self.events), 7):
                    await output.write(self.events[offset:offset + 7])
                if self.mode == "stall":
                    await self.response_gate.wait()
                if self.mode == "disconnect":
                    request.transport.close()
                    return output
                await output.write_eof()
                return output
            finally:
                self.active -= 1

        upstream_app = web.Application()
        async def prepare(request, response):
            if self.mode == "missing_content_type":
                response.headers.pop("Content-Type", None)
        upstream_app.on_response_prepare.append(prepare)
        upstream_app.router.add_post("/responses", handle)
        self.upstream = TestServer(upstream_app)
        await self.upstream.start_server()
        self.client = TestClient(TestServer(adapter.create_app(self.config,
            session_factory=lambda **options: RoutedSession(self, **options))))
        await self.client.start_server()

    def write_auth(self):
        self.auth_file.write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {
            "access_token": self.oauth, "account_id": self.account, "refresh_token": "never-copy-refresh-secret"}}))

    def all_secrets(self):
        return " ".join((self.adapter_token, self.oauth, self.account, self.proxy_token))

    async def asyncTearDown(self):
        self.response_gate.set()
        await self.client.close()
        await self.upstream.close()
        self.temp.cleanup()

    async def post(self, payload=None, **kwargs):
        return await self.client.post("/v1/responses", json=payload or dict(model=adapter.MODEL, input="synthetic request"),
            headers={"Authorization": "Bearer " + self.adapter_token, **kwargs.pop("headers", {})}, **kwargs)

    def audit(self):
        return [json.loads(line) for line in (self.directory / "audit.jsonl").read_text().splitlines()]

    async def test_authentication_for_every_endpoint(self):
        for path in ("/health", "/v1/models", "/v1/responses"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 401)
            self.assertNotIn(self.oauth, await response.text())
        response = await self.client.get("/v1/models", headers={"Authorization": "Bearer " + self.adapter_token})
        self.assertEqual((await response.json())["data"][0]["id"], adapter.MODEL)
        self.assertEqual(self.calls, [])

    async def test_rejects_model_routing_and_invalid_input_without_upstream(self):
        for payload in ({"model": "other"}, {"model": adapter.MODEL, "headers": {}},
            {"model": adapter.MODEL, "base_url": "https://attacker.invalid"},
            {"model": adapter.MODEL, "reasoning": "high"}, {"model": adapter.MODEL, "stream": "true"}):
            response = await self.post(payload)
            self.assertEqual(response.status, 400)
        self.assertEqual(self.calls, [])

    async def test_fixed_upstream_credentials_proxy_and_fast_high(self):
        response = await self.post(dict(model=adapter.MODEL, input="no identities here", reasoning={"effort": "low"},
            store=True, service_tier="default", max_output_tokens=512), headers={"X-Upstream-Secret": "injected", "ChatGPT-Account-ID": "attacker"})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["status"], "completed")
        url, call, options = self.calls[0]
        self.assertEqual(url, adapter.UPSTREAM)
        self.assertFalse(call["allow_redirects"])
        self.assertTrue(call["ssl"])
        self.assertFalse(options["trust_env"])
        self.assertEqual(options["timeout"].sock_read, 240)
        self.assertEqual(options["timeout"].connect, 30)
        self.assertEqual(options["timeout"].total, 1800)
        self.assertEqual(call["proxy"], "http://codex:" + self.proxy_token + "@127.0.0.1:17891")
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + self.oauth)
        self.assertEqual(call["headers"]["ChatGPT-Account-ID"], self.account)
        self.assertNotIn("X-Upstream-Secret", call["headers"])
        self.assertTrue(call["json"]["stream"])
        self.assertFalse(call["json"]["store"])
        self.assertNotIn("max_output_tokens", call["json"])
        self.assertEqual(call["json"]["reasoning"]["effort"], "high")
        self.assertEqual(call["json"]["service_tier"], "priority")

    async def test_real_codex_stream_without_content_type_still_requires_completion(self):
        self.mode = "missing_content_type"
        response = await self.post()
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["status"], "completed")
        self.events = b"<html>not an event stream</html>"
        response = await self.post()
        self.assertEqual(response.status, 502)
        self.assertNotIn("completed", await response.text())

    async def test_stream_preserves_function_namespace_and_exact_crlf_bytes(self):
        item = dict(type="function_call", name="send", namespace="qq_context", arguments='{"body":"hello"}', call_id="call_1")
        self.events = (frame(dict(type="response.output_item.done", item=item), crlf=True)
            + frame(complete([item]), crlf=True) + b"data: [DONE]\r\n\r\n")
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        self.assertEqual(await response.read(), self.events)
        for _ in range(100):
            if (self.directory / "audit.jsonl").exists():
                break
            await asyncio.sleep(.001)
        self.assertEqual(self.audit()[-1]["terminal"], "completed")

    async def test_nonstream_collects_only_real_completion(self):
        output = [dict(type="message", role="assistant", content=[dict(type="output_text", text="391")])]
        self.events = frame(dict(type="response.output_text.delta", delta="391")) + frame(complete(output))
        response = await self.post()
        self.assertEqual(await response.json(), complete(output)["response"])

    async def test_truncated_nonstream_is_error_not_completion(self):
        self.events = frame(dict(type="response.output_text.delta", delta="partial"))
        response = await self.post()
        self.assertEqual(response.status, 502)
        self.assertEqual((await response.json())["error"]["code"], "UPSTREAM_TRUNCATED")
        self.assertEqual(len(self.calls), 1)

    async def test_truncated_stream_is_transport_failure(self):
        self.events = frame(dict(type="response.output_text.delta", delta="partial"))
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        with self.assertRaises(aiohttp.ClientPayloadError):
            await response.read()
        self.assertNotEqual(self.audit()[-1]["terminal"], "completed")

    async def test_completion_is_withheld_until_clean_eof(self):
        self.events = frame(complete()) + b"data: {partial"
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        collected = bytearray()
        with self.assertRaises(aiohttp.ClientPayloadError):
            async for chunk in response.content.iter_any():
                collected.extend(chunk)
        self.assertNotIn(b"response.completed", collected)

    async def test_disconnect_is_not_replayed(self):
        self.mode = "disconnect"
        self.events = frame(dict(type="response.output_text.delta", delta="partial"))
        response = await self.post()
        self.assertEqual(response.status, 502)
        self.assertEqual(len(self.calls), 1)

    async def test_stalled_stream_reports_failure_before_relay_deadline(self):
        await self.client.close()
        self.client = TestClient(TestServer(adapter.create_app(
            {**self.config, "upstreamReadTimeout": 15},
            session_factory=lambda **options: RoutedSession(self, **options))))
        await self.client.start_server()
        self.mode = "stall"
        self.events = frame(dict(type="response.created", response=dict(id="resp_test")))
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        self.assertEqual(response.status, 200)
        raw = await asyncio.wait_for(response.read(), 18)
        self.assertIn(b"UPSTREAM_READ_TIMEOUT", raw)
        self.assertIn(b"response.failed", raw)
        self.assertNotIn(b"response.completed", raw)
        self.assertEqual(len(self.calls), 1)
        audit = self.audit()[-1]
        self.assertEqual(audit["errorClass"], "upstream_read_timeout")
        self.assertEqual(audit["eventCount"], 1)
        self.assertEqual(audit["byteCount"], len(self.events))
        self.assertIsInstance(audit["lastUpstreamEventElapsedMs"], int)
        self.assertGreaterEqual(audit["durationMs"], 14000)
        self.assertLess(audit["durationMs"], 18000)

    async def test_downstream_disconnect_is_not_classified_as_read_timeout(self):
        original = web.StreamResponse.write

        async def disconnected(output, data):
            if output.headers.get("X-Accel-Buffering") == "no":
                raise ConnectionResetError(self.all_secrets())
            return await original(output, data)

        with patch.object(web.StreamResponse, "write", disconnected):
            response = await self.post(dict(model=adapter.MODEL, stream=True))
            with self.assertRaises(aiohttp.ClientPayloadError):
                await response.read()
        self.assertEqual(self.audit()[-1]["errorClass"], "client_disconnect")
        self.assertEqual(len(self.calls), 1)
        for secret in self.all_secrets().split():
            self.assertNotIn(secret, (self.directory / "audit.jsonl").read_text())

    async def test_upstream_disconnect_stream_has_explicit_failure_without_retry(self):
        self.mode = "disconnect"
        self.events = frame(dict(type="response.output_text.delta", delta="synthetic partial"))
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        raw = await response.read()
        self.assertIn(b"response.failed", raw)
        self.assertIn(b"UPSTREAM_CONNECTION_ERROR", raw)
        self.assertNotIn(b"response.completed", raw)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.audit()[-1]["errorClass"], "upstream_connection_error")

    async def test_http_error_redaction_no_retry_and_redirect_rejected(self):
        for mode in ("http_error", "redirect"):
            self.mode = mode
            response = await self.post()
            raw = await response.text()
            self.assertIn(response.status, (502, 503))
            for secret in self.all_secrets().split():
                self.assertNotIn(secret, raw)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.seen), 2)

    async def test_upstream_error_event_is_redacted_and_not_success(self):
        for kind in ("error", "response.failed", "response.incomplete"):
            self.events = frame(dict(type=kind, error=dict(message=self.all_secrets())))
            response = await self.post()
            self.assertEqual(response.status, 502)
            self.assertEqual((await response.json())["error"]["code"], "UPSTREAM_TERMINAL_FAILURE")

    async def test_stream_error_body_and_transport_exceptions_do_not_leak(self):
        self.events = frame(dict(type="response.output_text.delta", delta="safe")) + frame(
            dict(type="error", message=self.all_secrets()))
        response = await self.post(dict(model=adapter.MODEL, stream=True))
        collected = bytearray()
        with self.assertRaises(aiohttp.ClientPayloadError):
            async for chunk in response.content.iter_any():
                collected.extend(chunk)
        for secret in self.all_secrets().split():
            self.assertNotIn(secret.encode(), collected)
        with patch.object(RoutedSession, "post", side_effect=aiohttp.ClientConnectionError(self.all_secrets())):
            response = await self.post()
            self.assertEqual(response.status, 502)
            raw = await response.text()
            for secret in self.all_secrets().split():
                self.assertNotIn(secret, raw)
        for secret in self.all_secrets().split():
            self.assertNotIn(secret, (self.directory / "audit.jsonl").read_text())

    async def test_audit_has_no_request_content_identity_or_credential(self):
        response = await self.post(dict(model=adapter.MODEL, input="private-user-task-do-not-audit"))
        await response.read()
        raw = (self.directory / "audit.jsonl").read_text()
        for secret in (*self.all_secrets().split(), "private-user-task-do-not-audit", "never-copy-refresh-secret"):
            self.assertNotIn(secret, raw)
        self.assertEqual(set(self.audit()[0]), {"requestId", "model", "effort", "tier", "returnedTier", "upstreamStatus", "terminal", "durationMs",
            "errorClass", "eventCount", "byteCount", "lastUpstreamEventElapsedMs"})
        self.assertIsNone(self.audit()[0]["errorClass"])
        self.assertEqual(self.audit()[0]["eventCount"], 2)

    async def test_requested_fast_and_returned_standard_are_not_conflated(self):
        terminal = complete()
        terminal["response"]["service_tier"] = "default"
        self.events = frame(terminal)
        response = await self.post()
        self.assertEqual((await response.json())["service_tier"], "default")
        self.assertEqual(self.audit()[-1]["tier"], "priority")
        self.assertEqual(self.audit()[-1]["returnedTier"], "default")

    async def test_auth_is_reloaded_without_exposing_refresh_token(self):
        await (await self.post()).read()
        self.oauth = "fresh-official-secret"
        self.write_auth()
        await (await self.post()).read()
        self.assertEqual(self.calls[-1][1]["headers"]["Authorization"], "Bearer fresh-official-secret")
        self.assertNotIn("refresh", json.dumps(self.calls[-1][1]))

    async def test_bad_auth_file_returns_sanitized_error_without_upstream(self):
        self.auth_file.write_text(self.all_secrets())
        response = await self.post()
        self.assertEqual(response.status, 502)
        self.assertEqual(self.calls, [])
        for secret in self.all_secrets().split():
            self.assertNotIn(secret, await response.text())

    async def test_bounded_frame_and_total_stream(self):
        self.events = frame(dict(type="response.output_text.delta", delta="x" * 300)) + frame(complete())
        with patch.object(adapter, "MAX_FRAME", 100):
            response = await self.post()
            self.assertEqual((await response.json())["error"]["code"], "UPSTREAM_EVENT_TOO_LARGE")
        with patch.object(adapter, "MAX_STREAM", 100):
            response = await self.post()
            self.assertEqual((await response.json())["error"]["code"], "UPSTREAM_RESPONSE_TOO_LARGE")

    async def test_concurrency_is_bounded(self):
        self.mode = "gated"
        tasks = [asyncio.create_task(self.post()) for _ in range(3)]
        for _ in range(100):
            if self.active == 2:
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.active, 2)
        self.assertEqual(len(self.calls), 2)
        self.response_gate.set()
        responses = await asyncio.gather(*tasks)
        for response in responses:
            self.assertEqual(response.status, 200)
            await response.read()
        self.assertEqual(self.max_active, 2)

    def test_insecure_config_is_rejected(self):
        for change in ({"host": "0.0.0.0"}, {"model": "other"}, {"serviceTier": "standard"}, {"concurrency": 50},
            {"upstreamReadTimeout": 14}, {"upstreamReadTimeout": 271}, {"upstreamReadTimeout": True},
            {"upstreamReadTimeout": "240"}):
            with self.assertRaises(ValueError):
                adapter.create_app({**self.config, **change})


if __name__ == "__main__":
    unittest.main()
