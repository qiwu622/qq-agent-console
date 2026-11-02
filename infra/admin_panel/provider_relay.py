"""QQ-only Responses relay. Immutable routes preserve running task configuration.

The public lane cannot select administrator routes, and neither lane can supply
an endpoint or upstream credential. There is no redirect or automatic retry.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from aiohttp.resolver import DefaultResolver

from .integrations import PublicResolver, response_json, validate_url
from .state import ApiFailure, PanelState
from .client_identity import strip_client_identity


def rewrite_model(value, route_id, expected_model=None):
    # Do not rewrite arbitrary tool arguments, text, usage, or response IDs.
    if isinstance(value, dict):
        if isinstance(value.get('model'), str):
            if expected_model is not None and value['model'] != expected_model:
                raise ApiFailure(502, 'MODEL_MISMATCH', 'upstream returned a different model')
            value['model'] = route_id
        if isinstance(value.get('response'), dict) and isinstance(value['response'].get('model'), str):
            if expected_model is not None and value['response']['model'] != expected_model:
                raise ApiFailure(502, 'MODEL_MISMATCH', 'upstream returned a different model')
            value['response']['model'] = route_id
    return value


def rewrite_event(frame, route_id, expected_model=None):
    result = []
    for line in frame.splitlines():
        if line.startswith(b'data:') and line[5:].strip() != b'[DONE]':
            try:
                value = rewrite_model(json.loads(line[5:].strip()), route_id, expected_model)
            except (ValueError, UnicodeError):
                raise ApiFailure(502, 'INVALID_EVENT', '上游事件格式无效')
            line = b'data: ' + json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
        result.append(line)
    return b'\n'.join(result) + b'\n\n'


def create_app(config):
    state = PanelState(config['stateDir'], config['bridgeDb'])
    scope_tokens = config.get('scopeTokens', {})
    if set(scope_tokens) != {'admin', 'public'} or any(not isinstance(v, str) or len(v) < 24 for v in scope_tokens.values()) or scope_tokens['admin'] == scope_tokens['public']:
        raise ValueError('separate strong administrator/public relay credentials required')
    gates = {scope: asyncio.Semaphore(2) for scope in scope_tokens}

    @web.middleware
    async def auth(request, handler):
        provided = request.headers.get('Authorization', '').removeprefix('Bearer ')
        scope = next((k for k, v in scope_tokens.items() if hmac.compare_digest(v, provided)), None)
        if scope is None:
            return web.json_response({'error': {'code': 'AUTH_REQUIRED', 'message': 'relay authentication required'}}, status=401)
        request['scope'] = scope
        try:
            return await handler(request)
        except ApiFailure as exc:
            return web.json_response({'error': {'code': exc.code, 'message': exc.message}}, status=exc.status)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return web.json_response({'error': {'code': 'UPSTREAM_UNAVAILABLE', 'message': 'upstream unavailable; request not replayed'}}, status=502)

    async def health(request):
        return web.json_response(dict(status='ready', scope=request['scope'], protocol='responses', immutableRoutes=True))

    async def models(request):
        with state.db() as db:
            rows = db.execute('SELECT id,body FROM provider_routes WHERE scope=? ORDER BY created DESC', (request['scope'],)).fetchall()
        return web.json_response(dict(object='list', data=[dict(id=row['id'], object='model', owned_by='qq-model-relay', name=json.loads(row['body'])['modelId']) for row in rows]))

    async def responses(request):
        try:
            payload = await request.json()
        except (ValueError, UnicodeError):
            raise ApiFailure(400, 'INVALID_JSON', 'invalid JSON')
        if not isinstance(payload, dict) or not isinstance(payload.get('model'), str):
            raise ApiFailure(400, 'ROUTE_REQUIRED', 'an immutable QQ model route is required')
        exposed_model = payload['model']
        route_id = exposed_model
        legacy = not re.fullmatch(r'qqroute_[a-f0-9]{32}', route_id)
        if legacy:
            # Migration overlap only: the literal old default can address one
            # already-authorised immutable route for its own scope. It cannot
            # select a different model, endpoint, or newly edited provider.
            route_id = config.get('legacyRoutes', {}).get(request['scope'], '')
            if not route_id:
                raise ApiFailure(400, 'ROUTE_REQUIRED', 'an immutable QQ model route is required')
        route = state.route(route_id, request['scope'])
        if legacy and route['modelId'] != exposed_model:
            raise ApiFailure(400, 'ROUTE_REQUIRED', 'legacy model does not match its immutable migration route')
        if route['protocol'] != 'openai_compatible':
            raise ApiFailure(422, 'PROTOCOL_UNSUPPORTED', 'only verified Responses endpoints are supported')
        base = validate_url(route['baseUrl'], route.get('trustedLocalEndpoint', False))
        endpoint = base + ('' if urlsplit(base).path else '/v1') + '/responses'
        payload['model'] = route['modelId']
        if config.get('filterClientIdentity', False):
            payload = strip_client_identity(payload)
        # No upstream credential or routing header is taken from a model request.
        headers = {'Authorization': 'Bearer ' + route['apiKey'], 'Content-Type': 'application/json'}
        resolver = DefaultResolver() if route.get('trustedLocalEndpoint') else PublicResolver()
        async with gates[request['scope']]:
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False),
                                            timeout=aiohttp.ClientTimeout(total=1800, sock_read=300), trust_env=False) as http:
                async with http.post(endpoint, json=payload, headers=headers, allow_redirects=False) as upstream:
                    if upstream.status != 200:
                        return web.json_response({'error': {'code': 'UPSTREAM_HTTP_ERROR', 'message': f'upstream HTTP {upstream.status}; request not replayed'}}, status=upstream.status if 400 <= upstream.status < 600 else 502)
                    if not payload.get('stream'):
                        value = rewrite_model(await response_json(upstream, 16 * 1024 * 1024), exposed_model, route['modelId'])
                        return web.json_response(value)
                    if 'text/event-stream' not in upstream.headers.get('Content-Type', ''):
                        raise ApiFailure(502, 'STREAM_REQUIRED', 'upstream did not return an event stream')
                    output = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})
                    await output.prepare(request)
                    pending = bytearray()
                    try:
                        async for chunk in upstream.content.iter_chunked(16384):
                            pending.extend(chunk)
                            if len(pending) > 8 * 1024 * 1024:
                                raise ValueError('event too large')
                            # SSE accepts CRLF. Normalise only complete frames.
                            while True:
                                match = re.search(br'\r?\n\r?\n', pending)
                                if not match:
                                    break
                                frame = bytes(pending[:match.start()])
                                del pending[:match.end()]
                                await output.write(rewrite_event(frame, exposed_model, route['modelId']))
                        if pending.strip():
                            raise ValueError('incomplete upstream event')
                        await output.write_eof()
                    except (ApiFailure, ValueError, aiohttp.ClientError, asyncio.TimeoutError, ConnectionResetError):
                        # A truncated event stream must stay truncated. Never invent
                        # response.completed or retry possibly side-effecting turns.
                        output.force_close()
                        if request.transport:
                            request.transport.close()
                    return output

    app = web.Application(middlewares=[auth], client_max_size=48 * 1024 * 1024)
    app['state'] = state
    app.router.add_get('/health', health)
    app.router.add_get('/v1/models', models)
    app.router.add_post('/v1/responses', responses)
    return app


if __name__ == '__main__':
    config = json.loads(Path(os.environ.get('QQ_PROVIDER_RELAY_CONFIG', '/etc/qq-provider-relay/config.json')).read_text())
    web.run_app(create_app(config), host=config['host'], port=int(config.get('port', 6196)), access_log=None, print=None)
