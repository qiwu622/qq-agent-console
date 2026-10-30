"""Read-only, independent probes. Process liveness is never QQ readiness."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from datetime import datetime

import aiohttp

from .integrations import response_json
from .state import ApiFailure, now_iso


class HealthProbes:
    def __init__(self, config, bridge_config):
        self.config = config
        self.bridge_config = bridge_config
        self._credential = None
        self._credential_until = 0
        self._credential_fingerprint = ''
        self._auth_lock = asyncio.Lock()
        self._sample_lock = asyncio.Lock()
        self._cache = (0, [])

    @property
    def settings(self):
        return self.config.get('health', {})

    async def _json(self, http, method, url, *, headers=None, payload=None):
        async with http.request(method, url, json=payload, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=4), allow_redirects=False) as r:
            if r.status != 200:
                raise ApiFailure(503, 'HEALTH_UPSTREAM_FAILED', '状态接口未能通过探测')
            data = await response_json(r, limit=32768)
            if not isinstance(data, dict):
                raise ApiFailure(503, 'HEALTH_INVALID_RESPONSE', '状态接口返回内容无效')
            return data

    async def _napcat_auth(self, http):
        async with self._auth_lock:
            path = self.settings.get('napcatConfig')
            if not path or not self.settings.get('napcatUrl'):
                raise ApiFailure(503, 'QQ_HEALTH_UNCONFIGURED', 'QQ 登录检查尚未配置')
            try:
                token = json.loads(Path(path).read_text(encoding='utf-8')).get('token', '')
            except (OSError, ValueError):
                raise ApiFailure(503, 'QQ_HEALTH_CREDENTIAL_UNAVAILABLE', 'QQ 状态凭据暂不可读')
            if not isinstance(token, str) or not token:
                raise ApiFailure(503, 'QQ_HEALTH_CREDENTIAL_UNAVAILABLE', 'QQ 状态凭据未配置')
            fingerprint = hashlib.sha256((token + '.napcat').encode()).hexdigest()
            if self._credential and self._credential_until > time.monotonic() and fingerprint == self._credential_fingerprint:
                return self._credential
            data = await self._json(http, 'POST', self.settings['napcatUrl'].rstrip('/') + '/api/auth/login', payload={'hash': fingerprint})
            credential = (data.get('data') or {}).get('Credential')
            if data.get('code') != 0 or not credential:
                raise ApiFailure(503, 'QQ_HEALTH_AUTH_FAILED', 'QQ 状态认证失败，检查接入配置')
            self._credential = credential
            self._credential_until = time.monotonic() + 600
            self._credential_fingerprint = fingerprint
            return credential

    async def _napcat(self, http, action):
        credential = await self._napcat_auth(http)
        data = await self._json(http, 'POST', self.settings['napcatUrl'].rstrip('/') + '/api/' + action,
                                headers={'Authorization': 'Bearer ' + credential}, payload={})
        if data.get('code') != 0:
            # A failed mutation is never retried; the next read may authenticate anew.
            self._credential_until = 0
            raise ApiFailure(503, 'QQ_STATUS_UNCONFIRMED', 'QQ 状态未确认，请稍后刷新')
        return data.get('data') or {}

    async def qq_login(self, http):
        if not self.settings.get('napcatConfig'):
            return dict(configured=False, isLogin=False, isOffline=False, accountMatches=False,
                        expectedAccount='', loginError='QQ 登录管理尚未配置', observedAt=now_iso())
        status = await self._napcat(http, 'QQLogin/CheckLoginStatus')
        info = await self._napcat(http, 'QQLogin/GetQQLoginInfo')
        expected = str(self.settings.get('expectedAccount') or '')
        observed = str(info.get('uin') or '')
        logged = status.get('isLogin') is True and status.get('isOffline') is not True
        matches = bool(expected and observed == expected)
        error = '' if logged and matches else '登录的 QQ 账号与机器人配置不一致' if logged else 'QQ 已离线，请检查登录状态' if status.get('isOffline') else 'QQ 登录未完成，需要扫码确认'
        result = dict(configured=True, isLogin=logged, isOffline=status.get('isOffline') is True,
                      accountMatches=matches, expectedAccount=expected, loginError=error, observedAt=now_iso())
        # Expose only an authenticated same-origin image; never the NapCat token or login URL.
        if not logged and not status.get('isOffline') and self.settings.get('qrPath'):
            result['qrImageUrl'] = '/admin/api/v1/qq/login/qr'
        return result

    async def refresh_qr(self, http):
        status = await self.qq_login(http)
        if not status.get('configured'):
            raise ApiFailure(503, 'QQ_HEALTH_UNCONFIGURED', 'QQ 登录管理尚未配置')
        if status['isLogin'] or status['isOffline']:
            raise ApiFailure(409, 'QQ_ALREADY_LOGGED_IN', '已有 QQ 登录会话，不重新登录或切换账号')
        await self._napcat(http, 'QQLogin/RefreshQRcode')
        self._cache = (0, [])
        return await self.qq_login(http)

    async def _account(self, http):
        if self.config.get('authMode')=='local' and not self.settings.get('napcatUrl'):
            return await self._transport(http)
        status = await self.qq_login(http)
        if not status['configured']:
            return 'unknown', status['loginError'], 'not_configured', False
        if status['isLogin'] and status['accountMatches']:
            return 'healthy', '机器人账号已登录；消息通道单独检测', 'online', False
        return 'offline', status['loginError'], 'login_required' if not status['isLogin'] else 'account_mismatch', True

    async def _transport(self, http):
        base = self.settings.get('bridgeUrl')
        path = Path(self.config['stateDir']) / 'health-connection.json'
        if not base or not path.exists():
            return 'unknown', 'OneBot 运行检查尚未配置', 'not_configured', False
        connection = json.loads(path.read_text())
        data = await self._json(http, 'GET', base.rstrip('/') + '/internal/transport-health',
                                headers={'Authorization': 'Bearer ' + connection['token']})
        expected = str(self.settings.get('expectedAccount') or '')
        if data.get('connected') is True and data.get('online') is True and data.get('good') is True and expected and str(data.get('accountId') or '') == expected:
            return 'healthy', '已通过 QQ 接入适配器 → OneBot 的只读状态请求与回执', 'acknowledged', False
        if data.get('connected') is True and str(data.get('accountId') or '') != expected:
            return 'offline', '消息通道回执的 QQ 账号与机器人配置不一致或身份未确认', 'account_mismatch', True
        return 'offline', '消息通道未通过状态回执检查；不会重放旧消息', 'transport_unavailable', True

    async def _desktop(self, http):
        config = self.bridge_config()
        base = config.get('desktop_codex_endpoint')
        if not base:
            return 'unknown', '电脑桥接入口尚未配置', 'not_configured', False
        data = await self._json(http, 'GET', base.rstrip('/') + '/health')
        if data.get('ok') is True and data.get('service') == 'desktop-codex-bridge':
            return 'healthy', '电脑桥接入口可达；不代表桌面解锁或 Codex 任务正在执行', 'reachable', False
        return 'unknown', '入口响应未能确认电脑桥接身份', 'unverified', False

    async def desktop_monitoring(self, http):
        unknown = dict(available=False, workerState='unknown', total=0, hasMore=False,
                       watches=[], observedAt=now_iso(), message='监控状态暂未核对，请稍后刷新或在管理员私聊查询“桌面监控状态”。')
        base = self.settings.get('bridgeUrl')
        path = Path(self.config['stateDir']) / 'health-connection.json'
        if not base or not path.exists():
            return unknown
        try:
            connection = json.loads(path.read_text())
            data = await self._json(http, 'GET', base.rstrip('/') + '/internal/desktop-monitoring',
                                    headers={'Authorization':'Bearer ' + connection['token']})
            if data.get('available') is not True or data.get('workerState') not in ('running','stopped'):
                return unknown
            timestamp = datetime.fromisoformat(data['observedAt']).timestamp()
            if not -5 <= time.time()-timestamp <= 30:
                return unknown
            rows, total = data['watches'], data['total']
            if not isinstance(rows,list) or len(rows)>12 or type(total) is not int or total<len(rows) or type(data.get('hasMore')) is not bool or data['hasMore']!=(total>len(rows)):
                return unknown
            watches=[]
            for row in rows:
                if not isinstance(row,dict) or row.get('state') not in ('watching','completed','failed','interrupted','cancelled','stopped','expired'):
                    return unknown
                for key,limit in (('id',128),('title',100),('expiresAt',64)):
                    if not isinstance(row.get(key),str) or len(row[key])>limit:return unknown
                if type(row.get('autoResume')) is not bool or type(row.get('connectionUnconfirmed')) is not bool:return unknown
                for key in ('resumeConfirmed','resumeUnconfirmed','noticeUnconfirmed'):
                    if type(row.get(key)) is not int or row[key]<0:return unknown
                datetime.fromisoformat(row['expiresAt'])
                if row.get('lastNoticeAt') is not None:datetime.fromisoformat(row['lastNoticeAt'])
                watches.append({key:row[key] for key in ('id','title','state','autoResume','expiresAt','connectionUnconfirmed','resumeConfirmed','resumeUnconfirmed','noticeUnconfirmed','lastNoticeAt')})
            return dict(available=True,workerState=data['workerState'],watches=watches,total=total,
                        hasMore=data['hasMore'],observedAt=data['observedAt'])
        except Exception:
            return unknown

    async def components(self, http, force=False):
        async with self._sample_lock:
            if not force and self._cache[0] > time.monotonic() - 15:
                return self._cache[1]
            async def probe(item_id, name, function):
                started = time.monotonic()
                try:
                    status, summary, reason, required = await function(http)
                except Exception:
                    status, summary, reason, required = 'offline', '状态请求失败或超时，需要检查连接', 'probe_failed', True
                return dict(id=item_id, name=name, status=status, summary=summary,
                            reasonCode=reason, actionRequired=required, lastCheckTime=now_iso(),
                            latencyMs=round((time.monotonic() - started) * 1000))
            rows = await asyncio.gather(probe('qq-account', 'QQ 账号登录', self._account),
                                        probe('onebot', 'QQ 消息通道', self._transport),
                                        probe('windows-bridge', '电脑桥接入口', self._desktop))
            self._cache = (time.monotonic(), rows)
            return rows

    async def close(self, http):
        if self._credential and http and not http.closed:
            try:
                await self._json(http, 'POST', self.settings['napcatUrl'].rstrip('/') + '/api/auth/logout',
                                 headers={'Authorization': 'Bearer ' + self._credential}, payload={})
            except Exception:
                pass
        self._credential = None
