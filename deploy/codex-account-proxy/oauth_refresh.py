"""Bounded, single-flight renewal through Codex's managed authentication API.

Usage::

    loader = RefreshingAuthLoader('/root/.codex-official/auth.json')
    app = create_app(config, auth_loader=loader)

This module never submits a model request, logs subprocess output, or implements
the OAuth refresh grant itself. Only the official CLI touches the refresh token.
The JWT payload is read solely as a scheduling hint, not signature verification.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import math
import os
from pathlib import Path
import re
import signal
import time


MAX_AUTH_BYTES = 256 * 1024
MAX_RPC_LINE = 64 * 1024
MAX_RPC_MESSAGES = 64
REFRESH_MARGIN = 120
CLI = '/usr/local/bin/codex-official'


class AuthRefreshUnavailable(Exception):
    """A fixed safe error; no chained subprocess or credential diagnostics."""
    code = 'ACCOUNT_REFRESH_UNAVAILABLE'

    def __init__(self):
        super().__init__(self.code)


def read_auth_document(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_AUTH_BYTES + 1)
    if len(raw) > MAX_AUTH_BYTES:
        raise AuthRefreshUnavailable()
    return json.loads(raw)


def credentials_and_expiry(document):
    if not isinstance(document, dict) or document.get('auth_mode') != 'chatgpt':
        raise AuthRefreshUnavailable()
    tokens = document.get('tokens')
    if not isinstance(tokens, dict):
        raise AuthRefreshUnavailable()
    access, account = tokens.get('access_token'), tokens.get('account_id')
    if not all(isinstance(value, str) and value and len(value) <= MAX_RPC_LINE
               and not re.search(r'[\r\n]', value) for value in (access, account)):
        raise AuthRefreshUnavailable()
    parts = access.split('.')
    if len(parts) != 3 or not re.fullmatch(r'[A-Za-z0-9_-]+', parts[1]):
        raise AuthRefreshUnavailable()
    try:
        raw = base64.b64decode(parts[1] + '=' * (-len(parts[1]) % 4), altchars=b'-_', validate=True)
        claims = json.loads(raw)
        expiry = claims.get('exp') if isinstance(claims, dict) else None
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry):
            raise ValueError()
    except (ValueError, UnicodeError, OverflowError):
        raise AuthRefreshUnavailable() from None
    return {'access_token': access, 'account_id': account}, expiry


class RefreshingAuthLoader:
    """One instance per adapter process; injected readers receive ``auth_path``.

    ``auth_reader(path)`` returns the full auth document (sync or async).
    ``subprocess_factory(*argv, **kwargs)`` follows create_subprocess_exec.
    ``clock()`` returns Unix seconds. Error text and public return values never
    contain the refresh token, email, subprocess output, or decoded JWT claims.
    """

    def __init__(self, auth_path='/root/.codex-official/auth.json', *,
                 subprocess_factory=None, clock=None, auth_reader=None,
                 timeout=25, cleanup_timeout=.5, failure_cooldown=30):
        if not 0 < timeout <= 25 or not 0 < cleanup_timeout <= 1 or not 0 < failure_cooldown <= 60:
            raise ValueError('refresh bounds are invalid')
        self.auth_path = auth_path
        self.subprocess_factory = subprocess_factory or asyncio.create_subprocess_exec
        self.clock = clock or time.time
        self.auth_reader = auth_reader or read_auth_document
        self.timeout = timeout
        self.cleanup_timeout = cleanup_timeout
        self.failure_cooldown = failure_cooldown
        self._lock = asyncio.Lock()
        self._retry_after = 0

    async def _read(self):
        try:
            value = self.auth_reader(self.auth_path)
            if inspect.isawaitable(value):
                value = await value
            return credentials_and_expiry(value)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise AuthRefreshUnavailable() from None

    async def __call__(self):
        credentials, expiry = await self._read()
        if expiry > self.clock() + REFRESH_MARGIN:
            return credentials
        async with self._lock:
            # Another caller may have replaced the file while we waited.
            credentials, expiry = await self._read()
            if expiry > self.clock() + REFRESH_MARGIN:
                return credentials
            if self.clock() < self._retry_after:
                raise AuthRefreshUnavailable()
            try:
                await asyncio.wait_for(self._renew(), timeout=self.timeout)
                fresh, expiry = await self._read()
                if fresh['account_id'] != credentials['account_id'] or expiry <= self.clock() + REFRESH_MARGIN:
                    raise AuthRefreshUnavailable()
            except asyncio.CancelledError:
                raise
            except Exception:
                self._retry_after = self.clock() + self.failure_cooldown
                raise AuthRefreshUnavailable() from None
            self._retry_after = 0
            return fresh

    @staticmethod
    async def _send(process, value):
        process.stdin.write(json.dumps(value, separators=(',', ':')).encode() + b'\n')
        await process.stdin.drain()

    @staticmethod
    async def _receive(process, request_id):
        total = 0
        for _ in range(MAX_RPC_MESSAGES):
            line = await process.stdout.readline()
            total += len(line)
            if not line or len(line) > MAX_RPC_LINE or total > 1024 * 1024:
                raise AuthRefreshUnavailable()
            try:
                value = json.loads(line)
            except (ValueError, UnicodeError):
                raise AuthRefreshUnavailable() from None
            if not isinstance(value, dict):
                raise AuthRefreshUnavailable()
            if value.get('id') != request_id:
                continue
            if 'error' in value or not isinstance(value.get('result'), dict):
                raise AuthRefreshUnavailable()
            return value['result']
        raise AuthRefreshUnavailable()

    async def _renew(self):
        process = None
        try:
            options = dict(stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                           stderr=asyncio.subprocess.DEVNULL, limit=MAX_RPC_LINE + 1)
            if os.name == 'posix':
                # The npm launcher spawns the Rust binary. Own a process group
                # so timeout cleanup includes that child, never other Codex jobs.
                options['start_new_session'] = True
            process = await self.subprocess_factory(CLI, 'app-server', '--listen', 'stdio://', **options)
            await self._send(process, {'id': 1, 'method': 'initialize', 'params': {
                'clientInfo': {'name': 'qq_official_auth', 'title': 'QQ official auth renewal', 'version': '1.0'}}})
            await self._receive(process, 1)
            await self._send(process, {'method': 'initialized', 'params': {}})
            await self._send(process, {'id': 2, 'method': 'account/read', 'params': {'refreshToken': True}})
            result = await self._receive(process, 2)
            account = result.get('account')
            if not isinstance(account, dict) or account.get('type') != 'chatgpt':
                raise AuthRefreshUnavailable()
        finally:
            if process is not None:
                # A request can be cancelled while a timeout is already
                # stopping its process. Shield this bounded cleanup so a
                # second cancellation cannot strand the Rust child.
                cleanup = asyncio.create_task(self._cleanup(process))
                interrupted = False
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        interrupted = True
                cleanup.result()
                if interrupted:
                    raise asyncio.CancelledError()

    @staticmethod
    def _signal(process, force):
        if process.returncode is not None:
            return
        try:
            if os.name == 'posix' and isinstance(getattr(process, 'pid', None), int):
                os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif force:
                process.kill()
            else:
                process.terminate()
        except ProcessLookupError:
            pass

    async def _cleanup(self, process):
        try:
            process.stdin.close()
        except (AttributeError, OSError):
            pass
        self._signal(process, False)
        try:
            await asyncio.wait_for(process.wait(), timeout=self.cleanup_timeout)
        except asyncio.TimeoutError:
            self._signal(process, True)
            try:
                await asyncio.wait_for(process.wait(), timeout=self.cleanup_timeout)
            except asyncio.TimeoutError:
                raise AuthRefreshUnavailable() from None
