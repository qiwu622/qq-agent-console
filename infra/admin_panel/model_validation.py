"""Bounded endpoint probes, never QQ tools or user conversation history.

An endpoint probe is deliberately not called Harness validation: the production
executor must still acknowledge its own immutable configuration at task start.
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import struct
import time
import zlib
from urllib.parse import urlsplit

import aiohttp
from aiohttp.resolver import DefaultResolver

from .integrations import PublicResolver, response_json, validate_url
from .state import ApiFailure, identity, now_iso


PROTOCOLS = {'codex': 'openai_compatible', 'deepseek-harness': 'openai_compatible', 'claude-code': 'anthropic'}


def fingerprint(state, draft):
    provider = state.get('provider', draft.get('providerId', ''))
    fields = {k: draft.get(k) for k in ('providerId', 'modelId', 'harnessId', 'reasoningEffort', 'enableReasoning')}
    fields.update(baseUrl=provider['baseUrl'], protocol=provider['protocol'], credential=identity(state.secret(provider['id'])))
    return identity(json.dumps(fields, sort_keys=True))


def latest_validation(state, draft):
    key = fingerprint(state, draft)
    values = [v for v in state.list('model_validation') if v.get('fingerprint') == key]
    return max(values, key=lambda v: v.get('createdAt', '')) if values else None


def solid_png(rgb):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data) & 0xffffffff)
    raw = b''.join(b'\0' + bytes(rgb) * 32 for _ in range(32))
    return base64.b64encode(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 32, 32, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')).decode()


class EndpointProbe:
    def __init__(self, provider, key, draft):
        self.provider, self.key, self.draft = provider, key, draft
        self.harness = draft['harnessId']
        expected = PROTOCOLS.get(self.harness)
        if not expected or provider['protocol'] != expected:
            raise ApiFailure(422, 'PROBE_UNSUPPORTED', '该模型协议与 Harness 尚无对应验证适配器')
        self.base = validate_url(provider['baseUrl'], bool(provider.get('trustedLocalEndpoint')))
        self.http = None

    async def __aenter__(self):
        resolver = DefaultResolver() if self.provider.get('trustedLocalEndpoint') else PublicResolver()
        self.http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False),
                                        timeout=aiohttp.ClientTimeout(total=60), trust_env=False)
        return self

    async def __aexit__(self, *args):
        await self.http.close()

    async def send(self, payload):
        route = '/responses' if self.harness == 'codex' else '/messages' if self.harness == 'claude-code' else '/chat/completions'
        endpoint = self.base + ('' if urlsplit(self.base).path else '/v1') + route
        headers = {'Authorization': 'Bearer ' + self.key}
        if self.harness == 'claude-code':
            headers = {'x-api-key': self.key, 'anthropic-version': '2023-06-01'}
        payload = {'model': self.draft['modelId'], 'stream': False, **payload}
        if self.harness == 'codex':
            payload.update(store=False, max_output_tokens=512)
            if self.draft.get('reasoningEffort'):
                payload['reasoning'] = {'effort': self.draft['reasoningEffort']}
        else:
            payload.update(max_tokens=512)
            if self.harness == 'deepseek-harness':
                payload['thinking'] = {'type': 'enabled' if self.draft.get('enableReasoning', True) else 'disabled'}
                if self.draft.get('reasoningEffort'):
                    payload['reasoning_effort'] = self.draft['reasoningEffort']
        async with self.http.post(endpoint, json=payload, headers=headers, allow_redirects=False) as response:
            if response.status != 200:
                # Error bodies may echo a key, prompt, or upstream URL; never persist them.
                raise ApiFailure(502, 'PROBE_HTTP_ERROR', f'对应推理接口返回 HTTP {response.status}')
            value = await response_json(response, 2 * 1024 * 1024)
        if not isinstance(value, dict):
            raise ApiFailure(502, 'PROBE_INVALID_RESPONSE', '推理接口返回结构不正确')
        if self.harness == 'codex' and value.get('status') != 'completed':
            raise ApiFailure(502, 'PROBE_INCOMPLETE', 'Responses 未返回 completed 终止事件')
        if self.harness == 'claude-code' and value.get('stop_reason') not in ('end_turn', 'tool_use'):
            raise ApiFailure(502, 'PROBE_INCOMPLETE', 'Messages 未返回有效终止原因')
        if self.harness == 'deepseek-harness' and (not value.get('choices') or value['choices'][0].get('finish_reason') not in ('stop', 'tool_calls')):
            raise ApiFailure(502, 'PROBE_INCOMPLETE', 'Chat 接口未返回有效终止原因')
        return value

    def user(self, text, images=()):
        if self.harness == 'codex':
            content = [{'type': 'input_text', 'text': text}] + [{'type': 'input_image', 'image_url': 'data:image/png;base64,' + p} for p in images]
            return {'input': [{'role': 'user', 'content': content}]}
        if self.harness == 'claude-code':
            content = [{'type': 'text', 'text': text}] + [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': p}} for p in images]
        else:
            content = [{'type': 'text', 'text': text}] + [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + p}} for p in images]
        return {'messages': [{'role': 'user', 'content': content}]}

    def text(self, value):
        if self.harness == 'codex':
            return ''.join(c.get('text', '') for o in value.get('output', []) if o.get('type') == 'message' for c in o.get('content', []) if c.get('type') == 'output_text').strip()
        if self.harness == 'claude-code':
            return ''.join(c.get('text', '') for c in value.get('content', []) if c.get('type') == 'text').strip()
        return str(value['choices'][0]['message'].get('content') or '').strip()

    async def check_text(self):
        nonce = secrets.token_hex(8)
        value = await self.send(self.user('Reply with exactly this verification code and nothing else: ' + nonce))
        if self.text(value) != nonce:
            raise ApiFailure(422, 'PROBE_MISMATCH', '文本推理未返回本次随机校验值')
        return '文本输入与独立结果校验通过'

    async def check_tools(self):
        nonce, result = secrets.token_hex(8), secrets.token_hex(8)
        tool = dict(name='verification_echo', description='In-memory verification only; no external action.',
                    parameters=dict(type='object', properties={'nonce': {'type': 'string'}}, required=['nonce'], additionalProperties=False))
        payload = self.user('Call verification_echo with nonce ' + nonce + '. Then reply with exactly the code returned by the tool.')
        if self.harness == 'codex':
            payload.update(tools=[{'type': 'function', **tool}], tool_choice={'type': 'function', 'name': tool['name']})
        elif self.harness == 'claude-code':
            payload.update(tools=[dict(name=tool['name'], description=tool['description'], input_schema=tool['parameters'])], tool_choice={'type': 'tool', 'name': tool['name']})
        else:
            payload.update(tools=[{'type': 'function', 'function': tool}], tool_choice={'type': 'function', 'function': {'name': tool['name']}})
        first = await self.send(payload)
        if self.harness == 'codex':
            calls = [x for x in first.get('output', []) if x.get('type') == 'function_call']
            call = calls[0] if len(calls) == 1 else {}
            arguments = json.loads(call.get('arguments', '{}'))
            name = call.get('name')
            follow = {**payload, 'input': payload['input'] + first.get('output', []) + [{'type': 'function_call_output', 'call_id': call.get('call_id', ''), 'output': result}]}
        elif self.harness == 'claude-code':
            calls = [x for x in first.get('content', []) if x.get('type') == 'tool_use']
            call = calls[0] if len(calls) == 1 else {}
            arguments, name = call.get('input', {}), call.get('name')
            follow = {**payload, 'messages': payload['messages'] + [{'role': 'assistant', 'content': first.get('content', [])}, {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': call.get('id', ''), 'content': result}]}]}
        else:
            message = first['choices'][0]['message']
            calls = message.get('tool_calls', [])
            call = calls[0] if len(calls) == 1 else {}
            arguments = json.loads(call.get('function', {}).get('arguments', '{}'))
            name = call.get('function', {}).get('name')
            follow = {**payload, 'messages': payload['messages'] + [message, {'role': 'tool', 'tool_call_id': call.get('id', ''), 'content': result}]}
        if name != tool['name'] or arguments != {'nonce': nonce}:
            raise ApiFailure(422, 'PROBE_TOOL_MISMATCH', '未收到匹配本次校验参数的真实工具调用')
        follow.pop('tool_choice', None)
        second = await self.send(follow)
        if self.text(second) != result:
            raise ApiFailure(422, 'PROBE_TOOL_RESULT_MISMATCH', '工具结果续接未返回本次随机结果')
        return '真实工具调用与工具结果续接通过；未调用 QQ 或外部操作'

    async def check_images(self):
        palette = [('red', (255, 0, 0)), ('green', (0, 220, 0)), ('blue', (0, 0, 255)), ('yellow', (255, 255, 0)), ('black', (0, 0, 0)), ('white', (255, 255, 255))]
        selected = secrets.SystemRandom().sample(palette, 4)
        images = [solid_png(rgb) for _, rgb in selected]
        value = await self.send(self.user('Identify each of the four image colors in order. Reply only with four lowercase English color names separated by commas. Allowed names: red,green,blue,yellow,black,white.', images))
        observed = self.text(value).lower().replace(' ', '').replace('\n', '').rstrip('.')
        if observed != ','.join(name for name, _ in selected):
            raise ApiFailure(422, 'PROBE_IMAGE_MISMATCH', '四张原生图片的内容或顺序校验未通过')
        return '四张独立原生图片的内容与顺序通过；不代表所有视觉任务正确'


async def run_validation(state, validation_id, draft, provider=None, key=None):
    value = state.get('model_validation', validation_id)
    started = time.monotonic()
    provider = provider or state.get('provider', draft['providerId'])
    key = state.secret(provider['id']) if key is None else key
    value.update(status='running', observedAt=now_iso())
    state.put('model_validation', validation_id, value)
    try:
        async with EndpointProbe(provider, key, draft) as probe:
            for name in ('text', 'tools', 'images'):
                before = time.monotonic()
                try:
                    message = await getattr(probe, 'check_' + name)()
                    check = dict(capability=name, status='passed', message=message)
                except ApiFailure as exc:
                    check = dict(capability=name, status='failed', code=exc.code, message=exc.message)
                except asyncio.TimeoutError:
                    check = dict(capability=name, status='failed', code='PROBE_TIMEOUT', message='接口验证超时，未重试')
                except (aiohttp.ClientError, ValueError, KeyError, TypeError):
                    check = dict(capability=name, status='failed', code='PROBE_FAILED', message='连接或返回结构未通过校验，未重试')
                check['durationMs'] = round((time.monotonic() - before) * 1000)
                value['checks'].append(check)
                value['observedAt'] = now_iso()
                state.put('model_validation', validation_id, value)
        required = [c for c in value['checks'] if c['capability'] in ('text', 'tools')]
        value['status'] = 'passed' if len(required) == 2 and all(c['status'] == 'passed' for c in required) else 'failed'
        if fingerprint(state,draft) != value['fingerprint']:
            value['status'] = 'stale'
        value['message'] = '接口验证完成；Harness 是否已应用仍以执行回执为准'
    except asyncio.CancelledError:
        value.update(status='interrupted', message='验证已中断，未重试')
        raise
    except Exception:
        value.update(status='failed', message='接口验证无法完成，未修改生产配置')
    finally:
        value.update(completedAt=now_iso(), totalDurationMs=round((time.monotonic() - started) * 1000))
        state.put('model_validation', validation_id, value)
