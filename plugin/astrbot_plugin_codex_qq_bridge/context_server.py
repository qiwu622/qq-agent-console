from __future__ import annotations

import json
import hmac
import mimetypes
import os
import asyncio
import shutil
import uuid
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
import logging
logger = logging.getLogger("qq-agent")

from .store import BridgeStore
from .conversation_state import ConversationState
from .task_page import HTML as TASK_PAGE
from .stream_io import StreamLimitExceeded, read_stream_limited


class ScopedContextServer:
    def __init__(
        self,
        store: BridgeStore,
        host: str,
        port: int,
        max_file_mb: int = 100,
        tool_lister: Callable[[str], Awaitable[list[dict]]] | None = None,
        tool_caller: Callable[[str, str, dict], Awaitable[dict]] | None = None,
        health_reader: Callable[[str], Awaitable[dict]] | None = None,
        desktop_monitor_reader: Callable[[], Awaitable[dict]] | None = None,
        local_roots: list[Path] | None = None,
    ):
        self.store = store
        self.local_roots = tuple(Path(p).resolve() for p in (local_roots if local_roots is not None else ["/tmp", "/AstrBot/data"]))
        self.host = host
        self.port = int(port)
        self.max_bytes = max(1, min(int(max_file_mb), 100)) * 1024 * 1024
        self.tool_lister = tool_lister
        self.tool_caller = tool_caller
        self.health_reader = health_reader
        self.desktop_monitor_reader = desktop_monitor_reader
        self._runner: web.AppRunner | None = None
        self._http: aiohttp.ClientSession | None = None

    async def start(self):
        app = web.Application(client_max_size=1024 * 1024)
        app.router.add_get("/health", self.health)
        app.router.add_get('/internal/transport-health', self.transport_health)
        app.router.add_get('/internal/desktop-monitoring', self.desktop_monitoring)
        app.router.add_get("/v1/recent", self.recent)
        app.router.add_get("/v1/messages/{message_id}", self.message)
        app.router.add_get("/v1/attachments/{attachment_id}", self.attachment)
        app.router.add_get("/v1/tools", self.tools)
        app.router.add_get('/v1/tasks',self.tasks)
        app.router.add_get('/tasks',self.task_page)
        app.router.add_get('/tasks/api',self.task_view)
        app.router.add_post('/v1/attachment-receipts',self.attachment_receipts)
        app.router.add_post("/v1/tools/{tool_name}", self.call_tool)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()
        self._http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=35),
            raise_for_status=False,
        )
        logger.info("Codex QQ scoped context service listening on %s:%s", self.host, self.port)

    async def stop(self):
        jobs=list(getattr(self,'_prefetch_jobs',{}).values())
        for task in jobs:task.cancel()
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
        if self._http and not self._http.closed:
            await self._http.close()
        self._http = None
        if self._runner:
            await self._runner.cleanup()
        self._runner = None

    @staticmethod
    async def health(_request):
        return web.json_response({"ok": True})

    def _operator_connection(self, request):
        try:
            connection = json.loads((Path(self.store.path).parent / 'admin-panel' / 'health-connection.json').read_text())
        except (OSError, ValueError):
            raise web.HTTPServiceUnavailable(text='transport health not configured')
        token = connection.get('token', '')
        if not token or not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + token):
            raise web.HTTPUnauthorized(text='operator credential required')
        return connection

    async def transport_health(self, request):
        connection = self._operator_connection(request)
        if not self.health_reader:
            raise web.HTTPServiceUnavailable(text='transport health unavailable')
        result = await self.health_reader(str(connection.get('platformId', '')))
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    async def desktop_monitoring(self, request):
        self._operator_connection(request)
        if not self.desktop_monitor_reader:
            raise web.HTTPServiceUnavailable(text='desktop monitoring unavailable')
        return web.json_response(await self.desktop_monitor_reader(), headers={'Cache-Control':'no-store'})

    def _scope(self, request: web.Request) -> dict:
        value = request.headers.get("Authorization", "")
        if not value.startswith("Bearer "):
            raise web.HTTPUnauthorized(text="missing token")
        scope = self.store.context_token_scope(value[7:].strip())
        if not scope:
            raise web.HTTPForbidden(text="expired or invalid token")
        return scope

    def _umo(self, request: web.Request) -> str:
        return self._scope(request)['umo']

    async def recent(self, request: web.Request):
        scope = self._scope(request)
        try:
            limit = int(request.query.get("limit", "30"))
        except ValueError:
            raise web.HTTPBadRequest(text="invalid limit")
        rows = self.store.recent_messages(scope['umo'], limit=max(1, min(limit, 100)), max_message_row_id=scope['max_message_row_id'])
        return web.json_response({"messages": rows}, dumps=self._json_dumps)

    async def message(self, request: web.Request):
        scope = self._scope(request)
        result = self.store.message_detail(scope['umo'], request.match_info["message_id"], max_message_row_id=scope['max_message_row_id'])
        if not result:
            raise web.HTTPNotFound(text="message not found")
        return web.json_response(result, dumps=self._json_dumps)

    async def attachment(self, request: web.Request):
        scope = self._scope(request)
        item = self.store.attachment_source(scope['umo'], request.match_info["attachment_id"], max_message_row_id=scope['max_message_row_id'])
        if not item:
            raise web.HTTPNotFound(text="attachment not found")
        source = item["source"]
        kind = source.get("kind")
        if kind == "url":
            path, content_type = await self._cache_remote(item, return_path=True)
        elif kind == "path":
            path=await asyncio.to_thread(self._safe_path,str(source.get('path') or ''))
            content_type=item.get('mime_type') or mimetypes.guess_type(item.get('name') or path.name)[0] or 'application/octet-stream'
        else:
            raise web.HTTPBadRequest(text="attachment source unavailable")
        filename = item.get("name") or "attachment"
        if content_type=='application/octet-stream':content_type=mimetypes.guess_type(filename)[0] or content_type
        if request.query.get('view')=='content' and not content_type.startswith('image/'):
            try:
                offset=int(request.query.get('offset','0'))
                if not hasattr(self,'_reader_gate'):self._reader_gate=asyncio.Semaphore(2)
                async with self._reader_gate:
                    process=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).with_name('document_reader.py')),str(path),content_type,filename,str(offset),
                        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
                    try:
                        raw,_=await asyncio.wait_for(process.communicate(),25)
                    finally:
                        if process.returncode is None:process.kill();await process.wait()
                page=json.loads(raw) if raw else {'error':'文件解析超过资源限制，未完整读取'}
                if process.returncode or page.get('error'):raise ValueError(page.get('error') or '文件解析失败')
            except (ValueError,UnicodeError,ImportError) as exc:
                raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
            except asyncio.TimeoutError as exc:
                raise web.HTTPUnprocessableEntity(text='文件解析超过 25 秒，原文件保留，未标记完整读取') from exc
            state=ConversationState(self.store.path)
            member=state.item(item['message_row_id'])
            page['completeRead']=state.record_attachment_page(member['task_id'],item['id'],page) if member else False
            return web.json_response(dict(attachmentId=item['id'],name=filename,**page),dumps=self._json_dumps)
        headers = {"Content-Disposition": f'attachment; filename="{self._ascii_name(filename)}"'}
        response=web.FileResponse(path,headers=headers)
        response.content_type=content_type
        return response

    def prefetch_message(self, umo, row_id):
        if not hasattr(self,'_prefetch_jobs'):self._prefetch_jobs={}
        key=(umo,row_id)
        if key in self._prefetch_jobs:return
        if len(self._prefetch_jobs)>=64:
            self.store.audit('attachment_archive_deferred','pending archive capacity reached',umo=umo)
            return
        async def run():
            with self.store._connect() as db:
                ids=[r[0] for r in db.execute('SELECT id FROM attachments WHERE umo=? AND message_row_id=?',(umo,row_id))]
            for aid in ids:
                item=self.store.attachment_source(umo,aid)
                if not item or item['source'].get('kind')!='url':continue
                host=(urlparse(str(item['source'].get('url') or '')).hostname or '').lower()
                if not any(host==d or host.endswith('.'+d) for d in ('qq.com','qq.com.cn','qpic.cn','qlogo.cn','gtimg.cn','weiyun.com')):
                    continue  # Only automatically fetch QQ attachment CDN sources.
                try:
                    await self._cache_remote(item,return_path=True)
                except asyncio.CancelledError:raise
                except Exception:
                    self.store.audit('attachment_archive_failed','attachment_id='+aid+'; original source retained',umo=umo)
        job=asyncio.create_task(run())
        self._prefetch_jobs[key]=job
        job.add_done_callback(lambda done:self._prefetch_jobs.pop(key,None))

    async def _cache_remote(self, item, return_path=False):
        if not hasattr(self,'_archive_gate'):self._archive_gate=asyncio.Semaphore(2)
        async with self._archive_gate:
            current=self.store.attachment_source(item['umo'],item['id'])
            if current and current['source'].get('kind')=='path':
                path=await asyncio.to_thread(self._safe_path,current['source']['path'])
                mime=current.get('mime_type') or mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
                return (path,mime) if return_path else (await asyncio.to_thread(path.read_bytes),mime)
            root=Path(self.store.path).parent/'attachments'
            suffix=Path(item.get('name') or '').suffix
            if not re.fullmatch(r'\.[A-Za-z0-9]{1,11}',suffix):suffix=''
            target=root/(item['id']+suffix)
            root.mkdir(parents=True,exist_ok=True)
            if shutil.disk_usage(root).free < 1024**3+2*self.max_bytes:
                raise web.HTTPInsufficientStorage(text='附件保存空间不足，原记录仍保留')
            tmp=root/(uuid.uuid4().hex+'.tmp')
            try:
                if not self._http:raise web.HTTPServiceUnavailable(text='attachment downloader unavailable')
                url=str(item['source'].get('url') or '')
                if urlparse(url).scheme not in ('http','https'):raise web.HTTPBadRequest(text='invalid attachment URL')
                async with self._http.get(url,allow_redirects=True) as response:
                    if response.status!=200:raise web.HTTPBadGateway(text=f'attachment upstream HTTP {response.status}')
                    if response.content_length and response.content_length>self.max_bytes:
                        raise web.HTTPRequestEntityTooLarge(max_size=self.max_bytes,actual_size=response.content_length)
                    mime=(response.headers.get('Content-Type') or 'application/octet-stream').split(';')[0]
                    size=0
                    with tmp.open('xb') as output:
                        tmp.chmod(0o600)
                        async for chunk in response.content.iter_chunked(256*1024):
                            size+=len(chunk)
                            if size>self.max_bytes:raise web.HTTPRequestEntityTooLarge(max_size=self.max_bytes,actual_size=size)
                            await asyncio.to_thread(output.write,chunk)
                    if response.content_length is not None and size!=response.content_length:raise web.HTTPBadGateway(text='attachment incomplete')
                os.replace(tmp,target)
                source=dict(item['source'],kind='path',path=str(target),mimeType=mime,size=size)
                source.pop('url',None)
                with self.store._connect() as db:
                    db.execute('UPDATE attachments SET source_json=?,mime_type=?,size=? WHERE id=? AND umo=?',
                               (json.dumps(source,ensure_ascii=False),mime,size,item['id'],item['umo']))
                return (target,mime) if return_path else (await asyncio.to_thread(target.read_bytes),mime)
            finally:
                tmp.unlink(missing_ok=True)

    async def tools(self, request: web.Request):
        umo = self._umo(request)
        if not self.tool_lister:
            raise web.HTTPServiceUnavailable(text="QQ tools unavailable")
        tools = await self.tool_lister(umo)
        return web.json_response({"tools": tools}, dumps=self._json_dumps)

    async def tasks(self,request):
        scope=self._scope(request)
        state=ConversationState(self.store.path)
        return web.json_response({'tasks':state.list(scope['umo'],limit=100)},dumps=self._json_dumps)

    async def task_page(self,request):
        return web.Response(text=TASK_PAGE,content_type='text/html',headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})

    async def task_view(self,request):
        token=request.headers.get('Authorization','').removeprefix('Bearer ')
        try:tasks=ConversationState(self.store.path).view_tasks(token)
        except PermissionError as exc:raise web.HTTPForbidden(text=str(exc))
        return web.json_response({'tasks':tasks},dumps=self._json_dumps,headers={'Cache-Control':'no-store'})

    async def attachment_receipts(self,request):
        scope=self._scope(request)
        data=await request.json()
        ids=data.get('attachment_ids',[])
        if not isinstance(ids,list) or not ids or len(ids)>48:raise web.HTTPBadRequest(text='invalid attachment ids')
        state=ConversationState(self.store.path)
        for aid in ids:
            attachment=self.store.attachment_source(scope['umo'],str(aid),max_message_row_id=scope['max_message_row_id'])
            if not attachment:raise web.HTTPNotFound(text='attachment unavailable in this task scope')
            item=state.item(attachment['message_row_id'])
            if item:state.receipt(item['task_id'],'attachment_native',aid,'MCP image content')
        return web.json_response({'ok':True})

    async def call_tool(self, request: web.Request):
        umo = self._umo(request)
        if not self.tool_caller:
            raise web.HTTPServiceUnavailable(text="QQ tools unavailable")
        try:
            payload: Any = await request.json()
        except Exception as exc:
            raise web.HTTPBadRequest(text="invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="JSON body must be an object")
        arguments = payload.get("arguments", {})
        if not isinstance(arguments, dict):
            raise web.HTTPBadRequest(text="arguments must be an object")
        try:
            result = await self.tool_caller(
                umo,
                request.match_info["tool_name"],
                arguments,
            )
        except KeyError as exc:
            raise web.HTTPNotFound(text=str(exc)) from exc
        except PermissionError as exc:
            raise web.HTTPForbidden(text=str(exc)) from exc
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        except RuntimeError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
        except Exception as exc:
            logger.exception("Scoped QQ tool execution failed")
            raise web.HTTPBadGateway(text="QQ tool execution failed") from exc
        return web.json_response({"ok": True, "result": result}, dumps=self._json_dumps)

    async def _fetch_url(self, url: str) -> tuple[bytes, str]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise web.HTTPBadRequest(text="invalid attachment URL")
        if not self._http:
            raise web.HTTPServiceUnavailable(text="HTTP client unavailable")
        try:
            async with self._http.get(url, allow_redirects=True) as response:
                if response.status != 200:
                    raise web.HTTPBadGateway(text=f"attachment upstream HTTP {response.status}")
                length = response.content_length
                if length and length > self.max_bytes:
                    raise web.HTTPRequestEntityTooLarge(max_size=self.max_bytes, actual_size=length)
                try:
                    raw = await read_stream_limited(response.content, self.max_bytes)
                except StreamLimitExceeded as exc:
                    raise web.HTTPRequestEntityTooLarge(
                        max_size=self.max_bytes,
                        actual_size=exc.actual_size,
                    )
                content_type = (response.headers.get("Content-Type") or "application/octet-stream").split(";", 1)[0]
                return raw, content_type
        except web.HTTPException:
            raise
        except Exception as exc:
            logger.warning("QQ attachment download failed: %s", exc)
            raise web.HTTPBadGateway(text="attachment download failed")

    def _safe_path(self, raw_path: str) -> Path:
        path = Path(raw_path).resolve()
        allowed = self.local_roots
        if not any(path == root or root in path.parents for root in allowed):
            raise web.HTTPForbidden(text="local attachment path denied")
        try:
            size = path.stat().st_size
            if size > self.max_bytes:
                raise web.HTTPRequestEntityTooLarge(max_size=self.max_bytes, actual_size=size)
        except web.HTTPException:
            raise
        except OSError:
            raise web.HTTPNotFound(text="local attachment expired")
        return path

    def _read_safe_path(self, raw_path: str) -> tuple[bytes, str]:
        path=self._safe_path(raw_path)
        with path.open('rb') as source:raw=source.read(self.max_bytes+1)
        if len(raw)>self.max_bytes:raise web.HTTPRequestEntityTooLarge(max_size=self.max_bytes,actual_size=len(raw))
        return raw,mimetypes.guess_type(path.name)[0] or 'application/octet-stream'

    @staticmethod
    def _ascii_name(value: str) -> str:
        result = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in value)
        return result[:160] or "attachment"

    @staticmethod
    def _json_dumps(value):
        return json.dumps(value, ensure_ascii=False)
