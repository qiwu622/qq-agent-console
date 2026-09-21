from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp
from aiohttp.resolver import DefaultResolver

from .state import ApiFailure, now_iso


class PublicResolver(DefaultResolver):
    """Validate the addresses actually handed to the HTTP connector, not a second DNS lookup."""
    async def resolve(self, host, port=0, family=socket.AF_INET):
        results = await super().resolve(host, port, family)
        if any(not ipaddress.ip_address(r['host']).is_global for r in results):
            raise ApiFailure(400, 'PRIVATE_ENDPOINT', '新服务商地址不能指向本机、内网或云元数据地址')
        return results


def validate_url(url, allow_private=False):
    p = urlsplit(str(url).strip())
    if p.scheme not in ('https', 'http') or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ApiFailure(400, 'INVALID_ENDPOINT', 'API 地址必须是无凭据、无查询参数的 HTTP(S) 地址')
    if not allow_private and p.scheme != 'https':
        raise ApiFailure(400, 'HTTPS_REQUIRED', '新服务商必须使用 HTTPS')
    try:
        address = ipaddress.ip_address(p.hostname)
    except ValueError:
        address = None
    if not allow_private and (p.hostname in ('localhost','localhost.localdomain') or address and not address.is_global):
        raise ApiFailure(400, 'PRIVATE_ENDPOINT', '新服务商地址不能指向本机或内网')
    return urlunsplit((p.scheme, p.netloc, p.path.rstrip('/'), '', ''))


async def response_json(response, limit=2 * 1024 * 1024):
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        data.extend(chunk)
        if len(data) > limit:
            raise ApiFailure(502, 'RESPONSE_TOO_LARGE', '上游返回内容过大')
    try:
        return json.loads(data)
    except (ValueError, UnicodeError):
        raise ApiFailure(502, 'INVALID_UPSTREAM_RESPONSE', '上游未返回有效 JSON')


class Connections:
    def __init__(self, state, bridge_config):
        self.state, self.bridge_config = state, bridge_config
        self.http = None
        self.tokens = {}

    async def start(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=False)

    async def close(self):
        await self.http.close()

    async def hapi(self, scope, method, path, payload=None):
        config = self.bridge_config()
        prefix = 'public_' if scope == 'public' else ''
        base = config.get(prefix+'hapi_endpoint','').rstrip('/')
        if not base:
            raise ApiFailure(503, 'EXECUTOR_UNAVAILABLE', '执行器入口未配置')
        cached = self.tokens.get(scope)
        if not cached or cached[1] < time.time():
            async with self.http.post(base+'/api/auth', json={'accessToken':config.get(prefix+'access_token','')}) as r:
                data=await response_json(r)
                if r.status != 200 or not data.get('token'):
                    raise ApiFailure(503,'EXECUTOR_AUTH_FAILED','执行器认证失败')
                cached=(data['token'],time.time()+600)
                self.tokens[scope]=cached
        async with self.http.request(method,base+path,json=payload,headers={'Authorization':'Bearer '+cached[0]},allow_redirects=False) as r:
            data=await response_json(r)
            if r.status not in (200,201,202):
                if r.status==401:
                    self.tokens.pop(scope,None)
                raise ApiFailure(502,'EXECUTOR_REQUEST_FAILED',f'执行器返回 HTTP {r.status}；未重发操作')
            return data

    async def discover(self, draft):
        original=self.state.get('provider',draft.get('providerId',''),False) if draft.get('providerId') else None
        merged={**(original or {}),**draft}
        base=validate_url(merged.get('baseUrl',''),bool(original and original.get('trustedLocalEndpoint') and merged.get('baseUrl')==original['baseUrl']))
        key=draft.get('apiKey','')
        if not key and original:
            if base!=original['baseUrl'] or merged['protocol']!=original['protocol']:
                raise ApiFailure(400,'CREDENTIAL_ORIGIN_CHANGED','更换地址或协议后请重新输入对应服务商密钥')
            key=self.state.secret(original['id'])
        if not key:
            raise ApiFailure(400,'CREDENTIAL_REQUIRED','请填写服务商 API Key')
        protocol=merged.get('protocol')
        if protocol=='custom':
            raise ApiFailure(422,'DISCOVERY_UNSUPPORTED','自定义协议尚无模型发现适配器，请手填模型 ID')
        headers={'Accept':'application/json'}
        if protocol=='anthropic':
            headers.update({'x-api-key':key,'anthropic-version':'2023-06-01'})
            endpoint=base+('/models' if base.endswith('/v1') else '/v1/models')
        elif protocol=='google_gemini':
            headers['x-goog-api-key']=key
            endpoint=base+('/models' if base.endswith(('/v1','/v1beta')) else '/v1beta/models')
        elif protocol=='openai_compatible':
            headers['Authorization']='Bearer '+key
            endpoint=base+('/models' if urlsplit(base).path else '/v1/models')
        else:
            raise ApiFailure(400,'INVALID_PROTOCOL','不支持的服务商协议')
        trusted=bool(original and original.get('trustedLocalEndpoint') and base==original['baseUrl'])
        connector=aiohttp.TCPConnector(resolver=DefaultResolver() if trusted else PublicResolver(),use_dns_cache=False)
        models=[]
        params={}
        try:
            async with aiohttp.ClientSession(connector=connector,timeout=aiohttp.ClientTimeout(total=25),trust_env=False) as http:
                for _ in range(10):
                    async with http.get(endpoint,headers=headers,params=params,allow_redirects=False) as r:
                        if r.status in (401,403):
                            raise ApiFailure(r.status,'PROVIDER_AUTH_FAILED','模型服务商认证失败，请检查密钥与账号权限')
                        if r.status==429:
                            raise ApiFailure(429,'PROVIDER_RATE_LIMITED','模型服务商限流，请稍后再试')
                        if r.status!=200:
                            raise ApiFailure(502,'PROVIDER_HTTP_ERROR',f'模型发现接口返回 HTTP {r.status}')
                        data=await response_json(r)
                    rows=data.get('models',[]) if protocol=='google_gemini' else data.get('data',[])
                    if not isinstance(rows,list):
                        raise ApiFailure(502,'INVALID_MODEL_LIST','上游模型列表结构无效')
                    for item in rows:
                        if not isinstance(item,dict):
                            continue
                        mid=item.get('name','').removeprefix('models/') if protocol=='google_gemini' else item.get('id','')
                        if isinstance(mid,str) and 0<len(mid)<=250:
                            models.append(dict(id=mid,name=str(item.get('displayName') or item.get('display_name') or mid)[:250],providerId=original['id'] if original else '',capabilities=[],lastDiscoveredAt=now_iso()))
                    if protocol=='google_gemini' and data.get('nextPageToken'):
                        params={'pageToken':data['nextPageToken']}
                    elif protocol=='anthropic' and data.get('has_more') and data.get('last_id'):
                        params={'after_id':data['last_id'],'limit':100}
                    else:
                        break
        except asyncio.TimeoutError:
            raise ApiFailure(504,'PROVIDER_TIMEOUT','模型发现超时，未修改已保存配置')
        except aiohttp.ClientError:
            raise ApiFailure(502,'PROVIDER_UNREACHABLE','无法连接模型发现接口，未修改已保存配置')
        models=list({m['id']:m for m in models}.values())
        updated=None
        if original and base==original['baseUrl'] and not draft.get('apiKey'):
            updated=self.state.put('provider',original['id'],{**original,'credentialStatus':'valid','lastTestTime':now_iso(),'discoveredModelsCount':len(models)},expected=original['version'])
        return {'models':models,'provider':updated,'observedAt':now_iso(),'source':'remote','serverNotice':'模型能力以执行器实际验证为准；模型名本身不代表支持图片或工具。'}
