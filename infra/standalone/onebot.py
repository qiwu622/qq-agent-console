"""OneBot v11 forward universal WebSocket, with correlated, non-replayed actions."""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import random
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import aiohttp

from plugin.astrbot_plugin_codex_qq_bridge import messages as M

LOG = logging.getLogger('qq-agent.onebot')


class OneBotError(RuntimeError): pass
class DeliveryUnknown(OneBotError): pass


def identifier(value):
    value = str(value or '')
    if not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise ValueError('Invalid QQ account/group ID')
    return value


def remote_url(value):
    """Messages cannot turn a remote attachment into a local file read."""
    value = str(value or '')
    parsed = urlsplit(value)
    return value if parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password else ''


class OneBotEvent:
    def __init__(self, raw, bot, platform_id):
        if type(raw.get('message_id')) not in (str, int) or not str(raw['message_id']).strip():
            raise ValueError('Message ID is required')
        if raw.get('message_type') not in ('private','group'):
            raise ValueError('Unsupported message type')
        self.bot = bot
        self.raw = raw
        self.sender = identifier(raw['user_id'])
        self.self_id = identifier(raw['self_id'])
        self.group = identifier(raw['group_id']) if raw['message_type'] == 'group' else ''
        parts = raw['message']
        if not isinstance(parts, list): raise ValueError('OneBot must use array message format')
        components, text = [], []
        self.unavailable_attachments = []
        for part in parts:
            kind, data = part.get('type'), part.get('data') or {}
            if kind == 'text':
                value = str(data.get('text') or '')
                components.append(M.Plain(value)); text.append(value)
            elif kind == 'at': components.append(M.At(str(data.get('qq') or '')))
            elif kind == 'reply': components.append(M.Reply(str(data.get('id') or '')))
            elif kind in ('image', 'mface', 'file'):
                # Keep a missing-file marker for explicit failure, never read raw.file.
                url = remote_url(data.get('url')) or remote_url(data.get('file'))
                value = {'type': kind, 'url': url, 'name': str(data.get('name') or Path(urlsplit(url).path).name or data.get('file_id') or kind)}
                if url: components.append(value)
                else:
                    text.append('[附件无法读取：QQ 未提供可用下载地址，请重新上传该附件]')
                    self.unavailable_attachments.append(dict(kind='unavailable',name=value['name'],
                        _archive_error='QQ 未提供可用附件下载地址，尚未读取'))
        self.message_str = ''.join(text)
        safe_raw = dict(raw, message=[{'type': 'text', 'data': {'text': self.message_str}}])
        self.message_obj = SimpleNamespace(message_id=str(raw['message_id']), group_id=self.group,
            message=components, raw_message=safe_raw, self_id=self.self_id)
        self.unified_msg_origin = f'{platform_id}:{"GroupMessage" if self.group else "FriendMessage"}:{self.group or self.sender}'
        self.stopped = False

    def get_sender_id(self): return self.sender
    def get_sender_name(self): return str((self.raw.get('sender') or {}).get('card') or (self.raw.get('sender') or {}).get('nickname') or self.sender)
    def get_group_id(self): return self.group
    def get_self_id(self): return self.self_id
    def get_session_id(self): return self.group or self.sender
    def get_messages(self): return self.message_obj.message
    def stop_event(self): self.stopped = True
    async def send(self, chain): return await send_chain(self.bot, self.group, self.sender, chain)


async def send_chain(bot, group, sender, chain):
    parts = []
    for part in chain.chain:
        if isinstance(part, M.Plain): parts.append({'type': 'text', 'data': {'text': part.text}})
        elif isinstance(part, M.At): parts.append({'type': 'at', 'data': {'qq': part.qq}})
        elif isinstance(part, M.Reply):
            # group_upload notices have a durable synthetic ID, not a QQ reply ID.
            if str(part.id).startswith('upload:'):
                if group: parts.append({'type':'at','data':{'qq':sender}})
            else: parts.append({'type': 'reply', 'data': {'id': part.id}})
        elif isinstance(part, M.Image):
            url = part.url
            if not url:
                path = Path(part.file)
                if path.stat().st_size > 100 * 1024**2: raise ValueError('Image exceeds size limit')
                url = 'base64://' + base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode('ascii')
            parts.append({'type': 'image', 'data': {'file': url}})
        elif isinstance(part, M.File):
            # NapCat file extension requires a shared path in the QQ host/container.
            parts.append({'type': 'file', 'data': {'file': part.url or part.file, 'name': part.name}})
        else: raise TypeError('Unsupported outbound message component')
    result = await bot.call_action('send_group_msg' if group else 'send_private_msg',
        **({'group_id': int(group)} if group else {'user_id': int(sender)}), message=parts)
    if not isinstance(result, dict) or not str(result.get('message_id') or '').strip():
        raise DeliveryUnknown('QQ 发送回执缺少消息编号；不会自动重发')
    return result


class OneBotConnection:
    def __init__(self, config):
        self.url, self.token = config['url'], config['token']
        self.self_id = identifier(config['selfId'])
        self.platform_id = config.get('platformId', 'onebot')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', self.platform_id): raise ValueError('Invalid platformId')
        self.timeout = float(config.get('actionTimeout', 20))
        self.ws = None
        self.pending = {}
        self.ready = asyncio.Event()
        self.connected_at = 0
        self.api = self

    async def prepare_attachments(self, raw):
        raw = copy.deepcopy(raw)
        for part in raw.get('message', []):
            data = part.get('data') or {}
            if part.get('type') != 'file' or remote_url(data.get('url')): continue
            file_id = str(data.get('file_id') or data.get('id') or '')
            if not file_id or len(file_id)>512: continue
            params = {'file_id':file_id}
            if raw.get('message_type') == 'group':
                params['group_id'] = int(identifier(raw.get('group_id')))
                if 'busid' in data: params['busid'] = data['busid']
                action = 'get_group_file_url'
            else: action = 'get_private_file_url'
            try:
                result = await self.call_action(action, **params)
                url = remote_url(result.get('url'))
                if url: data['url'] = url
            except OneBotError:
                LOG.warning('QQ file URL unavailable; attachment will remain unread')
        return raw

    async def call_action(self, action, **params):
        ws = self.ws
        if ws is None or ws.closed: raise OneBotError('QQ transport is disconnected')
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[echo] = future
        try:
            await ws.send_json({'action': action, 'params': params, 'echo': echo})
            result = await asyncio.wait_for(future, self.timeout)
        except (asyncio.TimeoutError, ConnectionError, aiohttp.ClientError) as error:
            raise DeliveryUnknown('QQ 操作结果未确认；不会自动重发') from error
        finally:
            self.pending.pop(echo, None)
        if result.get('status') != 'ok' or result.get('retcode') != 0:
            # Do not expose arbitrary upstream messages containing tokens or payloads.
            raise OneBotError(f'OneBot action rejected (retcode={result.get("retcode")})')
        return result.get('data') or {}

    def _disconnect(self):
        self.ready.clear()
        self.ws = None
        for future in list(self.pending.values()):
            if not future.done(): future.set_exception(DeliveryUnknown('QQ connection lost; action outcome is unknown'))

    async def _read(self, ws, ingest):
        async for frame in ws:
            if frame.type != aiohttp.WSMsgType.TEXT: continue
            try: data = json.loads(frame.data)
            except ValueError: continue
            if not isinstance(data, dict): continue
            echo = data.get('echo')
            if isinstance(echo, str) and echo in self.pending:
                future = self.pending[echo]
                if not future.done(): future.set_result(data)
                continue
            if data.get('post_type')=='notice' and data.get('notice_type')=='group_upload':
                file=data.get('file') or {}
                if not isinstance(file,dict) or not file.get('id'):continue
                data=dict(data,post_type='message',message_type='group',
                    message_id='upload:'+str(data.get('group_id'))+':'+str(file['id']),
                    message=[{'type':'file','data':dict(file,file_id=file['id'])}])
            if data.get('post_type') == 'message' and data.get('message_type') in ('private', 'group'):
                if str(data.get('self_id')) != self.self_id: continue
                if str(data.get('user_id')) == self.self_id: continue
                # Validation before persistence; no action execution in the reader.
                try: OneBotEvent(data, self, self.platform_id)
                except (ValueError, KeyError, TypeError, AttributeError):
                    LOG.warning('OneBot message rejected: invalid shape or non-array format')
                    continue
                await ingest(data)

    async def run(self, ingest):
        delay = 1
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=15)) as http:
            while True:
                reader = None
                try:
                    async with http.ws_connect(self.url, headers={'Authorization': 'Bearer ' + self.token},
                            heartbeat=25, max_msg_size=2*1024*1024) as ws:
                        self.ws = ws
                        reader = asyncio.create_task(self._read(ws, ingest))
                        login = await self.call_action('get_login_info')
                        if str(login.get('user_id')) != self.self_id: raise OneBotError('QQ account mismatch')
                        self.ready.set(); self.connected_at = time.time(); delay = 1
                        LOG.info('OneBot account verified; transport ready')
                        await reader
                except asyncio.CancelledError: raise
                except Exception as error:
                    LOG.warning('OneBot disconnected (%s); reconnecting without replaying actions', type(error).__name__)
                finally:
                    self._disconnect()
                    if reader:
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
                await asyncio.sleep(delay + random.random())
                delay = min(30, delay * 2)


class OneBotContext:
    def __init__(self, connection): self.connection = connection
    def get_platform_inst(self, platform_id):
        return self if platform_id == self.connection.platform_id and self.connection.ready.is_set() else None
    def get_client(self): return self.connection
    async def convert_message(self, raw): return dict(raw)
    def create_event(self, message): return OneBotEvent(message, self.connection, self.connection.platform_id)
    async def send_message(self, umo, chain):
        platform, kind, peer = umo.split(':', 2)
        if platform != self.connection.platform_id or kind not in ('GroupMessage', 'FriendMessage'): raise ValueError('Invalid conversation target')
        peer = identifier(peer)
        return await send_chain(self.connection, peer if kind == 'GroupMessage' else '', peer, chain)
    @staticmethod
    async def call_onebot(bot, action, **params): return await bot.call_action(action, **params)
